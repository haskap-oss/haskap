# harness/runtime/stack_holder.py
# Purpose: Standalone launcher (standard library only, run by the system Python with -I) that
#   holds one run's service stack (harness.runtime.service_stack): it makes a user and network
#   namespace of its own (rootless: this user is root only inside it) with loopback up and no
#   other interface, so nothing in it can reach anywhere else, and in it
#   * runs the stack's steps in order, each its own bubblewrap command already built and
#     checked by Haskap (confine_check.jailed) with no network of its own, so every one shares
#     this namespace's loopback: a service is started and waited for until its loopback port
#     accepts (or its ready file appears in the run's state folder); a job is run to its end
#     and must exit 0;
#   * serves each relay: a Unix socket Haskap named, each connection to it carried to one
#     loopback port of the stack (the only way into the stack, for Haskap's own side);
#   * with "egress" (manifest sandbox.stack.egress), gives the namespace one way out: every
#     TCP connection to ports 80 and 443 of an address outside loopback, and every DNS query,
#     is redirected (nftables, as harness.platform.linux.netjail does for a jail) to the in-namespace
#     relay (harness.platform.linux.netjail_forward, run here in threads of its own), which asks the
#     run's gate over its one Unix socket: the gate looks up and connects only the hosts the
#     manifest names, recording each connection; anything else reaches nowhere;
#   * on {"op": "end"} runs the stack's end jobs, then tears everything down; on its stdin's
#     end (Haskap is gone, however it ended, also while the steps still start), a SIGTERM or a
#     step's failure, tears down at once: every step's bubblewrap is ended, and then whatever
#     is left of them. A bubblewrap killed in the first milliseconds of its start leaves its
#     container running (only once all is mounted does that end with it): the system hands it
#     to this process, which ends it too. (Were this process itself killed in such a moment,
#     that one container could go on, in the stack's memory scope: harness.runtime.jail_tie
#     closes this for other jails with a shell, which these images need not have.)
#   bubblewrap makes a user namespace of its own inside this one (--unshare-user), so no step
#   holds any capability over this namespace: none can add an interface or a route.
# Used by: harness.runtime.service_stack (started in a memory-limited scope of its own),
#   tests/entries/test_service_stack.py.
#
#   python3 -I stack_holder.py SPEC.json
#
# SPEC: {"steps": [STEP...], "end": [STEP...], "relays": [{"socket", "port"}], "state": dir,
#        "egress": {"socket", "forwarder", "port", "tcp", "dns"} (optional)}
# STEP: {"name", "argv", "job", "port", "ready_file", "timeout_s", "log"}
# Its stdout is one JSON object per line: {"event": "up"|"done"|"failed"|"ready"|"exited"|
# "ended", ...}; its stdin, one per line: {"op": "end"}.

import contextlib
import ctypes
import fcntl
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

_LOCK = threading.Lock()
_PROCS = []
_DOWN = threading.Event()
# prctl's request that what loses its parent below this process becomes a child of it.
_PR_SET_CHILD_SUBREAPER = 36
# The ioctls that read and set an interface's flags, and IFF_UP.
_SIOCGIFFLAGS, _SIOCSIFFLAGS, _IFF_UP = 0x8913, 0x8914, 0x1


def _say(**event) -> None:
    # (Once Haskap is gone nobody hears it.)
    with _LOCK, contextlib.suppress(OSError, ValueError):
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()


def _fail(why: str) -> None:
    _say(event="failed", name="", why=why)
    sys.exit(125)


# Makes the namespaces, maps this user to root in them and brings loopback up (the only
# interface a new network namespace has).
def _namespaces() -> None:
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except (AttributeError, OSError) as exc:
        _fail(f"a user and network namespace of its own could not be made ({exc})")
    for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"),
                       ("gid_map", f"0 {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        req = struct.pack("16sH14s", b"lo", 0, b"")
        flags = struct.unpack("16sH14s", fcntl.ioctl(s, _SIOCGIFFLAGS, req))[1]
        fcntl.ioctl(s, _SIOCSIFFLAGS, struct.pack("16sH14s", b"lo", flags | _IFF_UP, b""))


def _accepts(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def _tail(path: str) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 1500))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


# Starts ``step``: a job is waited for to its end, a service until it is ready.
# Returns: "" when it is done or ready, else why not.
def _run_step(step: dict, state: str) -> str:
    # (None is started, unseen, while the others are ended.)
    with open(step["log"], "ab") as log, _LOCK:
        if _DOWN.is_set():
            return "the stack is being ended"
        try:
            p = subprocess.Popen(step["argv"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 env={}, start_new_session=True)
        except OSError as exc:
            return f"it could not start ({exc})"
        _PROCS.append((step["name"], p, bool(step.get("job"))))
    deadline = time.monotonic() + float(step.get("timeout_s") or 120)
    if step.get("job"):
        try:
            code = p.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _end(p)
            return f"it did not finish within {step.get('timeout_s')} s"
        _say(event="done", name=step["name"], code=code)
        return "" if code == 0 else f"it ended with exit code {code}: {_tail(step['log'])}"
    ready = os.path.join(state, step["ready_file"]) if step.get("ready_file") else ""
    while time.monotonic() < deadline:
        if p.poll() is not None:
            return f"it ended (exit code {p.returncode}) before it was ready: {_tail(step['log'])}"
        if (step.get("port") and _accepts(int(step["port"]))) or (ready and os.path.isfile(ready)):
            _say(event="up", name=step["name"])
            return ""
        time.sleep(0.25)
    return f"it was not ready within {step.get('timeout_s')} s: {_tail(step['log'])}"


def _end(p) -> None:
    if p.poll() is not None:
        return
    with contextlib.suppress(OSError):
        os.killpg(p.pid, signal.SIGTERM)
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(timeout=5)


# Returns: The processes whose parent is this one.
def _children() -> list[int]:
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            with contextlib.suppress(OSError, ValueError, IndexError), open(f"/proc/{name}/stat", "rb") as f:
                # (After the program's name, which may hold anything: its state, its parent.)
                if int(f.read().rpartition(b")")[2].split()[1]) == os.getpid():
                    found.append(int(name))
    return found


# Ends what is left of the steps once each was ended: the containers of those whose bubblewrap is gone, by
#   the first process of each, which takes all others in it along.
def _rest_ended() -> None:
    until = time.monotonic() + 10
    while (left := _children()) and time.monotonic() < until:
        for pid in left:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
            with contextlib.suppress(OSError):
                os.waitpid(pid, os.WNOHANG)
        time.sleep(0.01)


# Tears the stack down and ends this process: Haskap is gone, or asks for it.
def _gone(relays) -> None:
    _teardown(relays)
    os._exit(0)


# Waits until nobody can write to stdin any more: Haskap closed it, or ended. (What it wrote there stays to be
#   read: only the end is asked for.)
def _tied(relays) -> None:
    end = select.poll()
    end.register(0, 0)
    end.poll()
    _gone(relays)


def _pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(1 << 16)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)


def _relay(srv: socket.socket, port: int) -> None:
    while not _DOWN.is_set():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        try:
            up = socket.create_connection(("127.0.0.1", port), timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=_pump, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pump, args=(up, conn), daemon=True).start()


def _listen(path: str) -> socket.socket:
    import tempfile

    # Bound in a private folder beside it, made owner-only, then renamed into place (as
    # harness.runtime.sock_compat.bind_private does: this runs on its own, standard library
    # only): the process's umask is never changed.
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    where = tempfile.mkdtemp(prefix=".hxsock-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        inner = os.path.join(where, "s")
        srv.bind(inner)
        os.chmod(inner, 0o600)
        os.rename(inner, path)
    finally:
        try:
            os.rmdir(where)
        except OSError:
            pass
    if sys.platform == "linux":
        # (As harness.runtime.sock_compat.no_files, which says why. 83: SO_PASSRIGHTS.)
        with contextlib.suppress(OSError):
            srv.setsockopt(socket.SOL_SOCKET, 83, 0)
    srv.listen(32)
    return srv


# Tells of each service that ends while the stack runs (it should not), so Haskap can say so.
def _watch() -> None:
    told = set()
    while not _DOWN.wait(1.0):
        with _LOCK:
            procs = list(_PROCS)
        for name, p, job in procs:
            if not job and p.poll() is not None and name not in told:
                told.add(name)
                _say(event="exited", name=name, code=p.returncode)


def _teardown(relays) -> None:
    _DOWN.set()
    for srv in relays:
        with contextlib.suppress(OSError):
            srv.close()
    with _LOCK:
        procs = list(reversed(_PROCS))
    for _name, p, _job in procs:
        _end(p)
    _rest_ended()
    _say(event="ended")


# The nftables rules of a stack with egress: those of harness.platform.linux.netjail.
_EGRESS_RULES = """table ip haskap {{
 chain out {{
  type nat hook output priority -100;
  ip daddr != 127.0.0.0/8 tcp dport {{ 80, 443 }} redirect to :{tcp};
  udp dport 53 redirect to :{dns};
  tcp dport 53 redirect to :{dns};
 }}
 chain refuse {{
  type filter hook output priority 0;
  ip daddr != 127.0.0.0/8 meta l4proto tcp reject with tcp reset;
  ip daddr != 127.0.0.0/8 reject;
 }}
}}
"""


# Gives the namespace its one way out (SPEC "egress"): every address routed to loopback, the
# web and DNS redirected to the relay, the relay (netjail_forward's own serving code, loaded
# from its file) started in threads of this process, so it ends with the stack.
def _egress(spec: dict) -> None:
    import importlib.util

    tcp, dns = int(spec["tcp"]), int(spec["dns"])
    for argv, text in ((["/usr/sbin/ip", "route", "add", "default", "dev", "lo", "src",
                         "127.0.0.1"], None),
                       (["/usr/sbin/nft", "-f", "-"], _EGRESS_RULES.format(tcp=tcp, dns=dns))):
        # A literal system PATH, nothing of this process's environment.
        got = subprocess.run(argv, input=text, text=True, encoding="utf-8", errors="replace", capture_output=True,
                             env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, check=False)
        if got.returncode != 0:
            _fail(f"its way out could not be made: {(got.stderr or got.stdout).strip()[:300]}")
    found = importlib.util.spec_from_file_location("haskap_stack_forward", spec["forwarder"])
    mod = importlib.util.module_from_spec(found)
    found.loader.exec_module(mod)
    r, w = os.pipe()
    threading.Thread(target=mod._serve, args=(int(spec["port"]), tcp, dns, str(spec["socket"]),
                                              w), daemon=True).start()
    os.read(r, 1)
    os.close(r)


def main() -> None:
    if len(sys.argv) != 2:
        _fail("usage: stack_holder.py SPEC.json")
    with open(sys.argv[1], encoding="utf-8") as f:
        plan = json.load(f)
    state = str(plan.get("state") or "")
    _namespaces()
    ctypes.CDLL(None).prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    relays = []
    # (Each in a thread of its own: what this one holds at that moment is not waited for in vain.)
    signal.signal(signal.SIGTERM, lambda *_a: threading.Thread(target=_gone, args=(relays,)).start())
    threading.Thread(target=_tied, args=(relays,), daemon=True).start()
    if plan.get("egress"):
        _egress(plan["egress"])
    for step in plan.get("steps") or []:
        why = _run_step(step, state)
        if why:
            _say(event="failed", name=step["name"], why=why[-2000:])
            _teardown(relays)
            return
    for r in plan.get("relays") or []:
        srv = _listen(str(r["socket"]))
        relays.append(srv)
        threading.Thread(target=_relay, args=(srv, int(r["port"])), daemon=True).start()
    threading.Thread(target=_watch, daemon=True).start()
    _say(event="ready")
    for line in sys.stdin:
        try:
            op = json.loads(line).get("op")
        except (ValueError, AttributeError):
            continue
        if op == "end":
            for step in plan.get("end") or []:
                why = _run_step(step, state)
                if why:
                    _say(event="failed", name=step["name"], why=why[-2000:])
            break
    _teardown(relays)


if __name__ == "__main__":
    main()
