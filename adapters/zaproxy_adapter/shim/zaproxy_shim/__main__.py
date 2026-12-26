# adapters/zaproxy_adapter/shim/zaproxy_shim/__main__.py
# Runs inside the entry's jail. Talks to the container engine over its Docker socket, starts
# ZAP in its container, runs the scan its plan names (its baseline, full or API scan script, or
# its Automation Framework on a plan), copies in the files its options name, collects its JSON,
# HTML, Markdown and XML reports, converts the JSON to SARIF 2.1.0, and writes them to the
# outputs folder. Or serves ZAP as a server the person opens in Haskap's preview: its daemon
# (zap.sh -daemon, its API and the API's own web UI) or its desktop GUI through Webswing (the
# image's zap-webswing.sh, on the image's own Xvfb), each on the jail's loopback, every
# connection carried into the container by relay.py. Or as an intercepting proxy for the
# person's own browser ("proxy": its daemon, or its GUI, whose proxy port Haskap exposes on
# this computer's loopback for the run): its root certificate fetched from its API and kept
# as zap-root-ca.pem, the proxy's address in zap-api.json; the same root certificate on every
# run (ZAP's own -certfulldump on its first, its certificate and key kept in the entry's home;
# -certload on the next).
# ZAP's own connections (its spider, its scans, a page the person opens through it) go
# through the container's one way out, the run's gate on 127.0.0.1:18080 there, given to ZAP
# as its upstream proxy (its network add-on's httpProxy options): the container has no other
# network.
# On Windows (``WINDOWS``) there is no container: ZAP runs natively in this jail, its own release
# on its pinned Java (java.exe -jar, never zap.bat: HASKAP_ZAP_JAVA and HASKAP_ZAP_JAR), its home
# and /zap/wrk folders in the run's scratch folder. Its scans run its Automation Framework on a
# plan written here (``af_plan``: what its scan scripts do, as its own jobs), its daemon and
# proxy on the jail's loopback directly (the preview serves them), its upstream proxy the jail's
# way out (HASKAP_ZAP_WAY_OUT). ``run_native`` and ``serve_native``.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"

SARIF_VERSION = "2.1.0"
ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy"
REPORT_PATH_IN_CONTAINER = "/zap/wrk/report.json"
# The container's one way out (Haskap's container engine forwards 127.0.0.1:18080 in each exec
# to the run's gate), as ZAP's upstream proxy, and ZAP's -silent (no update checks or calls
# home): ZAP's options for every run.
WAY_OUT_PORT = 18080
ZAP_OPTIONS = ("-silent", "-config", "network.connection.httpProxy.enabled=true",
               "-config", "network.connection.httpProxy.host=127.0.0.1",
               "-config", f"network.connection.httpProxy.port={WAY_OUT_PORT}")
# relay.py's folder in the container, and Webswing's own port there (its jetty.properties).
RELAY_DIR = "/tmp/haskap-relay"
# Its proxy's root certificate authority in the container (ZAP's -certload reads it there,
# -certfulldump writes it there: its certificate and private key, PEM), kept in the entry's home
# across runs (the plan's ca_load or ca_keep, runner.root_ca); never in /zap/wrk, whose files
# are kept in the outputs.
CA_DIR = "/tmp/haskap-ca"
CA_NAME = "zap-root-ca-key.pem"
# relay.py's records (its BLOCK and MAGIC).
RELAY_BLOCK = 32768
RELAY_MAGIC = b"HXR1"
WEBSWING_PORT = 8080


# ZAP's own scan scripts (its packaged-scans documentation), by this adapter's entry points.
SCRIPTS = {"scan": "zap-baseline.py", "full": "zap-full-scan.py", "api": "zap-api-scan.py"}
WRK = "/zap/wrk"
# Its reports, as its scripts write them (-J JSON, -r HTML, -w Markdown, -x XML), in /zap/wrk.
REPORTS = {"report.json": "zap-report.json", "report.html": "zap-report.html",
           "report.md": "zap-report.md", "report.xml": "zap-report.xml"}


# What each scan went through once it ended with its report, in order, after its start (its graph:
# the manifest's signals). Its scripts print what they did only when they end.
WENT = {"scan": ("ZAP followed your app's links", "ZAP ran its passive rules"),
        "full": ("ZAP followed your app's links", "ZAP ran its passive rules",
                 "ZAP sent its attacks"),
        "api": ("ZAP read the API's definition", "ZAP ran its passive rules",
                "ZAP sent its attacks"),
        "automation": ("ZAP ran your plan's jobs",)}


# Effect: One line of what it is at, for its steps on the graph.
def _say(words: str) -> None:
    print(f"Haskap: {words}", flush=True)


# Effect: What a scan of ``mode`` went through is said.
def _say_went(mode: str) -> None:
    for words in (*WENT[mode], "ZAP wrote its alerts"):
        _say(words)


# Returns: The container engine's socket (DOCKER_HOST, which the runner sets to the one its
#   jail is given).
def _engine() -> str:
    import os

    return os.environ.get("DOCKER_HOST") or "unix:///run/haskap-docker.sock"


# Copies ``files`` (paths in the jail: a context file, a rule configuration, an API
# definition, an automation plan) into the container's /zap/wrk, by their own names.
def _put(container, files: list[str]) -> None:
    import io
    import tarfile

    if not files:
        return
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for f in files:
            tar.add(f, arcname=Path(f).name)
    container.put_archive(WRK, stream.getvalue())


# Returns: The bytes of ``path`` in ``container``, or None when it has none.
def _get(container, path: str) -> bytes | None:
    import io
    import tarfile

    try:
        bits, _stat = container.get_archive(path)
    except Exception:  # noqa: BLE001 - no such file, or the container gone
        return None
    with tarfile.open(fileobj=io.BytesIO(b"".join(bits))) as tar:
        member = tar.getmembers()[0]
        f = tar.extractfile(member)
        return f.read() if f is not None else None


# Returns: Its scan script's command for ``plan``: its target and reports, ZAP's own options
#   (ZAP_OPTIONS, with any -z the task gives after them), then the task's other options.
def scan_command(plan: dict) -> list[str]:
    import shlex

    options, extra = list(plan.get("options", [])), []
    while "-z" in options:
        i = options.index("-z")
        extra += shlex.split(options[i + 1]) if i + 1 < len(options) else []
        del options[i:i + 2]
    return [SCRIPTS[plan["mode"]], "-t", plan["target"],
            *(["-f", plan["format"]] if plan["mode"] == "api" else []),
            "-J", "report.json", "-r", "report.html", "-w", "report.md",
            "-x", "report.xml", "-z", shlex.join([*ZAP_OPTIONS, *extra]), "-s", "-I",
            *options]


# Returns: ZAP's own command for a server ``plan`` (daemon or gui) and the environment its
#   exec is given: for its daemon, zap.sh -daemon on the jail-facing port (its API key, when
#   the run made one, as api.key); for its GUI, the image's zap-webswing.sh, ZAP's options in
#   ZAP_WEBSWING_OPTS (as its script reads them: ZAP on 8090 behind Webswing on 8080).
def server_command(plan: dict) -> tuple[list[str], dict[str, str]]:
    import shlex

    key = (["-config", f"api.key={plan['apikey']}"] if plan.get("apikey") else [])
    # Its proxy's root certificate: the one kept from its earlier runs, loaded; else ZAP's new
    # one written out to be kept (ZAP's own -certload and -certfulldump).
    key += (["-certload", f"{CA_DIR}/{CA_NAME}"] if plan.get("ca_load") else
            ["-certfulldump", f"{CA_DIR}/{CA_NAME}"] if plan.get("ca_keep") else [])
    if (plan.get("serve") or plan["mode"]) == "daemon":
        return (["zap.sh", "-daemon", "-host", "127.0.0.1", "-port", str(plan["port"]),
                 *ZAP_OPTIONS, *key, *plan.get("options", [])], {})
    opts = ["-host", "127.0.0.1", "-port", str(plan.get("zap_port") or 8090), *ZAP_OPTIONS,
            "-config", "stats.pkg.webswing=1", *key, *plan.get("options", [])]
    return ["/zap/zap-webswing.sh"], {"ZAP_WEBSWING_OPTS": shlex.join(opts)}


# Returns: The bytes of the whole records (relay.py's: MAGIC, a length, the bytes, zeros to the
#   end of its block) at the start of ``buf``, and what is left of it after them.
# Errors: ValueError where ``buf`` does not start with a record.
def records(buf: bytes) -> tuple[list[bytes], bytes]:
    out = []
    while len(buf) >= 8:
        if buf[:4] != RELAY_MAGIC:
            raise ValueError("not a relay record")
        n = int.from_bytes(buf[4:8], "big")
        size = -(-(8 + n) // RELAY_BLOCK) * RELAY_BLOCK
        if len(buf) < size:
            break
        out.append(buf[8:8 + n])
        buf = buf[size:]
    return out, buf


# The ports whose server answers in the container (relay.py's <port>.up seen).
_UP: set = set()


# Returns: Whether ``container``'s server on ``port`` answers (relay.py wrote <port>.up), waiting
#   up to ``wait`` seconds for it; read with the engine's archive, never an exec.
def _up(container, port: int, wait: float) -> bool:
    import time

    end = time.monotonic() + wait
    while port not in _UP:
        if _get(container, f"{RELAY_DIR}/{port}.up") is not None:
            _UP.add(port)
            break
        if time.monotonic() > end:
            return False
        time.sleep(1)
    return True


# Carries one connection ``conn`` of the jail's loopback into ``container``'s server on
# ``port``: an exec of relay.py conn, whose output is what the server sends (in its records);
# what the client sends is dropped in its folder of the container's /tmp, piece by piece.
# Closes ``conn``.
def _carry(client, container, conn, port: int) -> None:
    import io
    import socket
    import tarfile
    import threading
    import uuid

    cid = uuid.uuid4().hex[:16]
    box = f"{RELAY_DIR}/c/{cid}"
    # Not before its server answers (relay.py's <port>.up): an exec started while ZAP starts
    # can stop it from starting. The client waits meanwhile, up to ten minutes.
    if not _up(container, port, 600):
        conn.close()
        return

    def drop(names_data: list[tuple[str, bytes]]) -> None:
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as tar:
            for name, data in names_data:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        container.put_archive(box, stream.getvalue())

    def send() -> None:
        import contextlib

        n = 0
        # (The client or the container gone: the connection ends, nothing else to do.)
        with contextlib.suppress(Exception):
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                drop([(str(n), data), (f"{n}.ok", b"")])
                n += 1
        with contextlib.suppress(Exception):
            drop([(f"{n}.end", b"")])

    try:
        ex = client.api.exec_create(container.id, ["python3", "-I", f"{RELAY_DIR}/relay.py",
                                                   "conn", str(port), cid])
        stream = client.api.exec_start(ex["Id"], stream=True, demux=True)
        threading.Thread(target=send, daemon=True).start()
        buf = b""
        for out, _err in stream:
            if out:
                got, buf = records(buf + out)
                for data in got:
                    conn.sendall(data)
    except Exception:  # noqa: BLE001, S110 - the client or the container gone: it just ends
        pass
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()


# Serves ZAP's daemon or GUI (``plan`` mode "daemon" or "gui") until it ends (its API's
# shutdown, the GUI's exit) or the run is stopped: ZAP in its container behind relay.py, and on
# the jail's loopback the port the person opens in the preview, each connection carried in
# (_carry). Its API key and address are written to zap-api.json first; the files ZAP left in
# /zap/wrk (its sessions, the reports it was asked for) are kept in wrk/ at the end.
# Returns: 0 when ZAP ended by itself or the run was stopped; 1 when it could not start.
def serve(plan: dict, outputs_dir: Path) -> int:
    import signal
    import socket
    import threading

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    kind = plan.get("serve") or plan["mode"]
    port = int(plan["port"])
    inner = port if kind == "daemon" else WEBSWING_PORT
    # (jail port, its port in the container): the page the person opens, and the GUI's ZAP's
    # own proxy port beside Webswing's when it is a proxy.
    served = [(port, inner)]
    proxy = int(plan.get("proxy_port") or 0)
    if proxy and proxy != port:
        served.append((proxy, proxy))
    import docker

    client = docker.DockerClient(base_url=_engine())
    try:
        container = client.containers.create(ZAP_IMAGE, command="sleep infinity", detach=True)
        container.start()
        try:
            # ZAP's home (/root/.ZAP, the container's user being root) made writable first: a
            # file put in it copies the image's folder up into the container's own layer, which
            # the GUI's ZAP, started by Webswing, otherwise fails to create its lock in.
            container.exec_run(["mkdir", "-p", WRK, f"{RELAY_DIR}/c", "/root/.ZAP", CA_DIR])
            container.exec_run(["touch", "/root/.ZAP/.haskap"])
            _put(container, plan.get("files") or [])
            _put_to(container, RELAY_DIR, [str(Path(__file__).with_name("relay.py"))])
            if plan.get("ca_load"):
                # Its proxy's root certificate kept from its earlier runs (-certload reads it).
                _put_bytes(container, CA_DIR, CA_NAME, Path(plan["ca_load"]).read_bytes())
            command, env = server_command(plan)
            ex = client.api.exec_create(
                container.id, ["python3", "-I", f"{RELAY_DIR}/relay.py", "run",
                               ",".join(str(i) for _p, i in served), "--", *command],
                environment=env, workdir=WRK)
            ended = threading.Event()
            log = outputs_dir / "zap-output.txt"

            def watch() -> None:
                with log.open("ab") as f:
                    try:
                        for chunk in client.api.exec_start(ex["Id"], stream=True):
                            f.write(chunk)
                            f.flush()
                    except Exception:  # noqa: BLE001, S110 - the engine gone: ZAP has ended
                        pass
                ended.set()

            threading.Thread(target=watch, daemon=True).start()
            listeners = []
            for jail_port, in_port in served:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", jail_port))
                srv.listen(64)
                srv.settimeout(0.5)
                listeners.append((srv, in_port))
            where = f"http://localhost:{port}/" + ("" if kind == "daemon" else "zap/")
            exposed = os.environ.get("HASKAP_EXPOSED_ADDRESS", "")
            (outputs_dir / "zap-api.json").write_text(json.dumps(
                {"mode": plan["mode"], "url": where,
                 **({"apikey": plan["apikey"]} if plan.get("apikey") else {}),
                 **({"proxy": exposed, "root_ca": "zap-root-ca.pem"} if proxy else {})},
                indent=1), encoding="utf-8")
            print(f"ZAP's {'API' if kind == 'daemon' else 'GUI'} opens at {where} "
                  "in the run's preview" + (f"; its API key is {plan['apikey']}"
                                            if plan.get("apikey") else ""), flush=True)
            if proxy:
                print(f"ZAP's proxy for your browser is at {exposed or '127.0.0.1:' + str(proxy)}"
                      " on this computer while the run lasts; its root certificate, for your "
                      "browser to trust, is zap-root-ca.pem in the run's outputs (and on "
                      "http://zap/ through the proxy)", flush=True)
                threading.Thread(target=_offer_ca,
                                 args=(plan, proxy, outputs_dir, stop, container),
                                 daemon=True).start()

            def accept(srv, in_port) -> None:
                while not (stop.is_set() or ended.is_set()):
                    try:
                        conn, _ = srv.accept()
                    except TimeoutError:
                        continue
                    except OSError:
                        break
                    threading.Thread(target=_carry, args=(client, container, conn, in_port),
                                     daemon=True).start()

            for srv, in_port in listeners[1:]:
                threading.Thread(target=accept, args=(srv, in_port), daemon=True).start()
            accept(*listeners[0])
            for srv, _in in listeners:
                srv.close()
            _keep_wrk(container, plan, outputs_dir)
            if plan["mode"] == "gui":
                # Webswing's own log (ZAP's output in its GUI sessions).
                data = _get(container, "/zap/webswing/webswing.out")
                if data is not None:
                    (outputs_dir / "webswing.log").write_bytes(data)
            return 0
        finally:
            try:
                container.kill()
                container.remove(force=True)
            except Exception:  # noqa: BLE001, S110 - already gone with the run's engine
                pass
    finally:
        client.close()


# ZAP's API paths that give its root certificate (its network add-on's, then core's older one).
ROOT_CA_PATHS = ("/OTHER/network/other/rootCaCert/", "/OTHER/core/other/rootcert/")


# Keeps ZAP's root certificate (the one it signs each site's certificate with, for the
# person's browser to trust) as zap-root-ca.pem in ``outputs_dir``, read from its API on the
# jail's ``port`` once ZAP answers there (up to ten minutes, or until ``stop``); then, for a
# root certificate ZAP made now (the plan's ca_keep), its certificate and private key, as ZAP
# wrote them in ``container`` (-certfulldump), kept in the entry's home for its next runs
# (_keep_ca); and says whether it is the one kept from earlier runs.
def _offer_ca(plan: dict, port: int, outputs_dir: Path, stop, container=None) -> None:
    import base64
    import http.client
    import time
    from urllib.parse import quote

    key = f"?apikey={quote(plan['apikey'])}" if plan.get("apikey") else ""
    end = time.monotonic() + 600
    while time.monotonic() < end and not stop.is_set():
        for path in ROOT_CA_PATHS:
            try:
                # (Its first request waits while ZAP starts: _carry holds it until then.)
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=600)
                c.request("GET", "http://zap" + path + key, headers={"Host": "zap"})
                r = c.getresponse()
                data = r.read()
                c.close()
            except (OSError, http.client.HTTPException):
                data, r = b"", None
            if r is not None and r.status == 200 and data:
                if not data.lstrip().startswith(b"-----BEGIN"):
                    b64 = base64.encodebytes(data).decode("ascii").replace("\n", "")
                    data = ("-----BEGIN CERTIFICATE-----\n" + "\n".join(
                        b64[i:i + 64] for i in range(0, len(b64), 64))
                        + "\n-----END CERTIFICATE-----\n").encode()
                (outputs_dir / "zap-root-ca.pem").write_bytes(data)
                print("ZAP's root certificate is in zap-root-ca.pem", flush=True)
                if plan.get("ca_load"):
                    same = _cert_body(data) == _cert_body(Path(plan["ca_load"]).read_bytes())
                    print("It is the one kept from ZAP's earlier runs here: a browser that "
                          "trusts it already needs nothing more" if same else
                          "ZAP did not load the root certificate kept from its earlier runs "
                          "(zap-output.txt says why): trust this one", flush=True)
                elif plan.get("ca_keep") and container is not None:
                    _keep_ca(plan, container, data)
                return
        time.sleep(2)


# Returns: The base64 body of the first certificate in PEM ``data``, without its line breaks.
def _cert_body(data: bytes) -> bytes:
    import re

    m = re.search(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", data,
                  re.DOTALL)
    return b"".join(m.group(1).split()) if m else b""


# Keeps the root certificate ZAP made now in ``container`` (its certificate and private key, as
# -certfulldump wrote them) at the plan's ca_keep in the entry's home, readable by its owner
# alone, when its certificate is ``served`` (the one ZAP's API gives): its later runs load it.
def _keep_ca(plan: dict, container, served: bytes) -> None:
    import time

    data = None
    for _ in range(30):
        # (On Windows its folder in the jail: _LocalCa.)
        data = (container.read() if isinstance(container, _LocalCa)
                else _get(container, f"{CA_DIR}/{CA_NAME}"))
        if data:
            break
        time.sleep(1)
    if not data or b"PRIVATE KEY-----" not in data or _cert_body(data) != _cert_body(served):
        print("ZAP's root certificate could not be kept for its next runs: its next run makes "
              "another", flush=True)
        return
    kept = Path(plan["ca_keep"])
    part = kept.with_name(kept.name + ".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(part, kept)
    why = {"expiring": "the one kept before was about to expire",
           "unreadable": "the one kept before could not be read"}.get(plan.get("ca_new"), "")
    print("ZAP made this root certificate now" + (f" ({why})" if why else "")
          + "; it is kept for its next proxy runs here, so a browser trusts it once", flush=True)


# Puts ``data`` into ``folder`` of ``container`` as file ``name``, readable by its owner alone.
def _put_bytes(container, folder: str, name: str, data: bytes) -> None:
    import io
    import tarfile

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o600
        tar.addfile(info, io.BytesIO(data))
    container.put_archive(folder, stream.getvalue())


# Copies ``files`` (paths in the jail) into ``folder`` of ``container``, by their own names.
def _put_to(container, folder: str, files: list[str]) -> None:
    import io
    import tarfile

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for f in files:
            tar.add(f, arcname=Path(f).name)
    container.put_archive(folder, stream.getvalue())


# Keeps the files ZAP left in its /zap/wrk (its sessions, folders and all, and the reports it
# was asked for), beside those it was given, in ``outputs_dir``/wrk.
def _keep_wrk(container, plan: dict, outputs_dir: Path) -> None:
    import io
    import tarfile

    try:
        bits, _stat = container.get_archive(WRK)
        data = b"".join(bits)
    except Exception:  # noqa: BLE001 - nothing left to keep
        return
    given = {Path(f).name for f in plan.get("files") or []}
    out = outputs_dir / "wrk"
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts[1:]
            if not parts or parts[0] in given or not (m.isfile() or m.isdir()):
                continue
            m.name = str(Path(*parts))
            tar.extract(m, out, filter="data")


def run_scan(plan: dict, outputs_dir: Path) -> int:
    import docker

    client = docker.DockerClient(base_url=_engine())
    _say("ZAP starts, to scan your app")
    try:
        container = client.containers.create(ZAP_IMAGE, command="sleep infinity", detach=True)
        container.start()
        try:
            container.exec_run(["mkdir", "-p", WRK])
            _put(container, plan.get("files") or [])
            mode = plan["mode"]
            if mode == "automation":
                # Its Automation Framework: the plan the task gives, run by ZAP itself.
                command = ["zap.sh", "-cmd", *ZAP_OPTIONS, "-autorun",
                           f"{WRK}/{Path(plan['plan']).name}"]
            else:
                command = scan_command(plan)
            code, output = container.exec_run(command, workdir=WRK)
            # (Why ZAP itself did not start is in its own log, which its scripts leave in the container.)
            own = b"" if (code or 0) in (0, 1, 2) else _get(container, f"{WRK}/zap.out") or b""
            (outputs_dir / "zap-output.txt").write_bytes(
                (output or b"") + (b"\nZAP's own log:\n" + own if own else b""))
            for inside, outside in REPORTS.items():
                data = _get(container, f"{WRK}/{inside}")
                if data is None:
                    continue
                (outputs_dir / outside).write_bytes(data)
            # An automation plan writes the reports its own jobs name: each file of /zap/wrk
            # that is not one it was given is kept.
            if mode == "automation":
                listing = container.exec_run(["ls", "-1", WRK]).output.decode().split()
                given = {Path(f).name for f in plan.get("files") or []}
                for name in listing:
                    if name in given or name in REPORTS:
                        continue
                    data = _get(container, f"{WRK}/{name}")
                    if data is not None:
                        (outputs_dir / "automation").mkdir(exist_ok=True)
                        (outputs_dir / "automation" / name).write_bytes(data)
            report = outputs_dir / "zap-report.json"
            if report.is_file():
                report_data = json.loads(report.read_text(encoding="utf-8"))
                (outputs_dir / "findings.sarif.json").write_text(
                    json.dumps(zap_to_sarif(report_data), indent=1), encoding="utf-8")
                _say_went(mode)
            elif mode == "automation":
                (outputs_dir / "findings.sarif.json").write_text(
                    json.dumps(zap_to_sarif({}), indent=1), encoding="utf-8")
                if (code or 0) in (0, 2):
                    _say_went(mode)
            # Its scripts exit 0 (nothing), 1 (failures), 2 (warnings) after a scan; 3 is its
            # own error.
            return 0 if (code or 0) in (0, 1, 2) else 1
        finally:
            container.kill()
            container.remove(force=True)
    finally:
        client.close()


def zap_to_sarif(zap_report: dict) -> dict:
    results = []
    for site in zap_report.get("site", []):
        for alert in site.get("alerts", []):
            risk = int(alert.get("riskcode", 0))
            level = {0: "none", 1: "note", 2: "warning", 3: "error"}.get(risk, "warning")
            rule_id = f"zap-{alert.get('pluginid', 'unknown')}"
            for instance in alert.get("instances", [{}]):
                uri = instance.get("uri", "")
                method = instance.get("method", "")
                loc = {"physicalLocation": {
                    "artifactLocation": {"uri": uri},
                }}
                results.append({
                    "ruleId": rule_id,
                    "level": level,
                    "message": {"text": f"[{method}] {alert.get('name', '')}: "
                                        f"{alert.get('desc', '').strip()[:200]}"},
                    "locations": [loc],
                })
    rules = {}
    for site in zap_report.get("site", []):
        for alert in site.get("alerts", []):
            rid = f"zap-{alert.get('pluginid', 'unknown')}"
            if rid not in rules:
                risk = int(alert.get("riskcode", 0))
                rules[rid] = {
                    "id": rid,
                    "shortDescription": {"text": alert.get("name", rid)},
                    "helpUri": alert.get("reference", ""),
                    "defaultConfiguration": {
                        "level": {0: "none", 1: "note", 2: "warning",
                                  3: "error"}.get(risk, "warning"),
                    },
                    "properties": {
                        "cweid": alert.get("cweid", ""),
                        "wascid": alert.get("wascid", ""),
                    },
                }
    return {
        "version": SARIF_VERSION,
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{
            "tool": {"driver": {
                "name": "OWASP ZAP",
                "semanticVersion": "2.17.0",
                "rules": list(rules.values()),
            }},
            "results": results,
        }],
    }


# ------------------------------------------------------------------ Windows: ZAP natively

# ZAP's Java's options there: no shared performance file (an AppContainer's temporary folder is
# its own anyway), at most half its job's memory limit for its heap.
JAVA_OPTIONS = ("-XX:-UsePerfData", "-Xmx2g")
# Its Automation Framework's report jobs, by the files its scan scripts write (REPORTS).
AF_REPORTS = (("traditional-json", "report.json"), ("traditional-html", "report.html"),
              ("traditional-md", "report.md"), ("traditional-xml", "report.xml"))
# Its scan scripts' defaults: the spider's minutes (-m) and the passive scan's (-T).
SPIDER_MINUTES = 1
PASSIVE_MINUTES = 5
# Its API scan's import job and that job's parameters, by the definition's format.
API_JOBS = {"openapi": ("openapi", "apiFile", "apiUrl"), "soap": ("soap", "wsdlFile", "wsdlUrl"),
            "graphql": ("graphql", "schemaFile", "schemaUrl")}


# Returns: ZAP's upstream proxy options on Windows: the jail's way out (HASKAP_ZAP_WAY_OUT,
#   host:port), with -silent, as ZAP_OPTIONS on Linux.
def native_options() -> tuple[str, ...]:
    host, _, port = (os.environ.get("HASKAP_ZAP_WAY_OUT") or f"127.0.0.1:{WAY_OUT_PORT}"
                     ).rpartition(":")
    return ("-silent", "-config", "network.connection.httpProxy.enabled=true",
            "-config", f"network.connection.httpProxy.host={host or '127.0.0.1'}",
            "-config", f"network.connection.httpProxy.port={port}")


# Returns: The command that starts ZAP natively with ``args``: its pinned Java running its
#   release's jar (HASKAP_ZAP_JAVA, HASKAP_ZAP_JAR), its home in ``home`` (made), Java's own home
#   and temporary folder there too (an AppContainer reads no profile of the person's).
def java_command(home: Path, args: list[str]) -> list[str]:
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / "tmp"
    tmp.mkdir(exist_ok=True)
    return [os.environ["HASKAP_ZAP_JAVA"], *JAVA_OPTIONS, f"-Duser.home={home}",
            f"-Djava.io.tmpdir={tmp}", "-jar", os.environ["HASKAP_ZAP_JAR"],
            "-dir", str(home / "zap"), *args]


# Returns: The values of ``options`` (its scan scripts' options, as runner.windows_options
#   allows them): {"-m": minutes, "-T": minutes, "-z": [ZAP's own options]}.
def native_values(options: list[str]) -> dict:
    import shlex

    out: dict = {"-z": []}
    i = 0
    while i < len(options):
        a = options[i]
        if a in ("-m", "-T") and i + 1 < len(options):
            out[a] = int(options[i + 1])
            i += 1
        elif a == "-z" and i + 1 < len(options):
            out["-z"] += shlex.split(options[i + 1])
            i += 1
        i += 1
    return out


# Returns: ZAP's Automation Framework plan for a scan ``plan`` (mode scan, full or api), its
#   files and reports in ``wrk``: what its scan scripts do, as its own jobs. Baseline: its
#   spider for -m minutes, then its passive rules (no attacks); full: its active scan after
#   them; API: the definition imported (from its file in ``wrk``, or its URL), then its active
#   scan. Its passive scan is waited for up to -T minutes, then the JSON, HTML, Markdown and
#   XML reports are written as its scripts write them (report.json, ...). JSON, which is YAML.
def af_plan(plan: dict, wrk: Path) -> dict:
    values = native_values(plan.get("options") or [])
    mode = plan["mode"]
    target = plan["target"]
    jobs: list[dict] = [{"type": "passiveScan-config",
                         "parameters": {"scanOnlyInScope": True, "maxAlertsPerRule": 10}}]
    if mode == "api":
        job, file_key, url_key = API_JOBS[plan.get("format") or "openapi"]
        given = plan.get("definition")
        params: dict = ({file_key: (wrk / given).as_posix()} if given else {url_key: target})
        if job == "openapi":
            params["targetUrl"] = target if given else ""
        elif job == "graphql":
            params["endpoint"] = target
        jobs.append({"type": job, "parameters": {k: v for k, v in params.items() if v}})
    else:
        jobs.append({"type": "spider", "parameters": {
            "maxDuration": values.get("-m", SPIDER_MINUTES)}})
    jobs.append({"type": "passiveScan-wait",
                 "parameters": {"maxDuration": values.get("-T", PASSIVE_MINUTES)}})
    if mode in ("full", "api"):
        jobs.append({"type": "activeScan", "parameters": {}})
        jobs.append({"type": "passiveScan-wait",
                     "parameters": {"maxDuration": values.get("-T", PASSIVE_MINUTES)}})
    for template, name in AF_REPORTS:
        jobs.append({"type": "report", "parameters": {
            "template": template, "reportDir": wrk.as_posix(), "reportFile": name}})
    return {"env": {"contexts": [{"name": "target", "urls": [target]}],
                    "parameters": {"failOnError": False, "failOnWarning": False,
                                   "progressToStdout": True}},
            "jobs": jobs}


# Copies ``files`` (paths in the jail) into ``folder`` by their own names.
def _copy_in(files: list[str], folder: Path) -> None:
    import shutil

    folder.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copyfile(f, folder / Path(f).name)


# Returns: The run's scratch folder (the jail's HOME, which the runner sets to it), where ZAP's
#   home and its /zap/wrk stand on Windows.
def _scratch() -> Path:
    return Path(os.environ.get("HOME") or os.environ.get("TMPDIR") or ".")


# Windows' run_scan: its scan (as an Automation Framework plan, ``af_plan``) or the person's own
# automation plan, run natively; its reports converted as on Linux.
# Returns: 0 when ZAP ran and wrote its report (or ran the person's plan); 1 otherwise.
def run_native(plan: dict, outputs_dir: Path) -> int:
    import subprocess

    scratch = _scratch()
    wrk = scratch / "wrk"
    _copy_in(plan.get("files") or [], wrk)
    mode = plan["mode"]
    _say("ZAP starts, to scan your app")
    if mode == "automation":
        af = wrk / Path(plan["plan"]).name
        extra: list[str] = []
    else:
        af = scratch / "zap-af-plan.yaml"
        af.write_text(json.dumps(af_plan(plan, wrk), indent=1), encoding="utf-8")
        extra = native_values(plan.get("options") or [])["-z"]
    command = java_command(scratch / "zap-home",
                           ["-cmd", *native_options(), *extra, "-autorun", str(af)])
    with (outputs_dir / "zap-output.txt").open("wb") as log:
        code = subprocess.run(command, cwd=wrk, stdout=log, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, check=False).returncode
    for inside, outside in REPORTS.items():
        if (wrk / inside).is_file():
            (outputs_dir / outside).write_bytes((wrk / inside).read_bytes())
    if mode == "automation":
        given = {Path(f).name for f in plan.get("files") or []}
        for f in sorted(wrk.iterdir()):
            if f.is_file() and f.name not in given and f.name not in REPORTS:
                (outputs_dir / "automation").mkdir(exist_ok=True)
                (outputs_dir / "automation" / f.name).write_bytes(f.read_bytes())
    report = outputs_dir / "zap-report.json"
    if report.is_file():
        (outputs_dir / "findings.sarif.json").write_text(json.dumps(
            zap_to_sarif(json.loads(report.read_text(encoding="utf-8"))), indent=1),
            encoding="utf-8")
        _say_went(mode)
        return 0
    if mode == "automation":
        (outputs_dir / "findings.sarif.json").write_text(json.dumps(zap_to_sarif({}), indent=1),
                                                         encoding="utf-8")
        if code in (0, 2):
            _say_went(mode)
        # Its Automation Framework exits 0 (done), 1 (its plan's errors), 2 (warnings).
        return 0 if code in (0, 2) else 1
    return 1


# Returns: Whether something listens on 127.0.0.1:``port`` in this jail, waiting up to ``wait``
#   seconds (or until ``proc`` ends).
def _listening(port: int, wait: float, proc) -> bool:
    import socket
    import time

    end = time.monotonic() + wait
    while time.monotonic() < end and proc.poll() is None:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            return True
        except OSError:
            time.sleep(1)
    return False


# Windows' serve: ZAP's daemon natively on the jail's loopback (``plan["port"]``, which the
# preview serves, and for its proxy the port exposed to this computer) until it ends or the run
# is stopped; its API key and address in zap-api.json, its root certificate offered and kept as
# on Linux (its -certfulldump into the scratch folder, its -certload from the entry's home); the
# files it left in its wrk folder kept in wrk/.
# Returns: 0 when ZAP ended by itself or was stopped; 1 when it could not start.
def serve_native(plan: dict, outputs_dir: Path) -> int:
    import shutil
    import signal
    import subprocess
    import threading

    stop = threading.Event()
    scratch = _scratch()
    wrk = scratch / "wrk"
    _copy_in(plan.get("files") or [], wrk)
    port = int(plan["port"])
    ca_dir = scratch / "ca"
    ca_dir.mkdir(parents=True, exist_ok=True)
    key = (["-config", f"api.key={plan['apikey']}"] if plan.get("apikey") else [])
    key += (["-certload", str(Path(plan["ca_load"]))] if plan.get("ca_load") else
            ["-certfulldump", str(ca_dir / CA_NAME)] if plan.get("ca_keep") else [])
    command = java_command(scratch / "zap-home", [
        "-daemon", "-host", "127.0.0.1", "-port", str(port), *native_options(), *key,
        *plan.get("options", [])])
    log = (outputs_dir / "zap-output.txt").open("ab")
    proc = subprocess.Popen(command, cwd=wrk, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)

    def end(*_a) -> None:
        stop.set()
        if proc.poll() is None:
            proc.terminate()

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    try:
        if not _listening(port, 600, proc):
            print("ZAP did not start (zap-output.txt says why)", flush=True)
            return 1
        proxy = int(plan.get("proxy_port") or 0)
        where = f"http://localhost:{port}/"
        exposed = os.environ.get("HASKAP_EXPOSED_ADDRESS", "")
        (outputs_dir / "zap-api.json").write_text(json.dumps(
            {"mode": plan["mode"], "url": where,
             **({"apikey": plan["apikey"]} if plan.get("apikey") else {}),
             **({"proxy": exposed, "root_ca": "zap-root-ca.pem"} if proxy else {})},
            indent=1), encoding="utf-8")
        print(f"ZAP's API opens at {where} in the run's preview"
              + (f"; its API key is {plan['apikey']}" if plan.get("apikey") else ""), flush=True)
        if proxy:
            print(f"ZAP's proxy for your browser is at {exposed or '127.0.0.1:' + str(proxy)}"
                  " on this computer while the run lasts; its root certificate, for your "
                  "browser to trust, is zap-root-ca.pem in the run's outputs (and on "
                  "http://zap/ through the proxy)", flush=True)
            threading.Thread(target=_offer_ca, args=(plan, proxy, outputs_dir, stop,
                                                     _LocalCa(ca_dir)), daemon=True).start()
        while proc.poll() is None and not stop.is_set():
            stop.wait(1)
        return 0
    finally:
        end()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        given = {Path(f).name for f in plan.get("files") or []}
        for f in sorted(wrk.iterdir()) if wrk.is_dir() else ():
            if f.name in given:
                continue
            (outputs_dir / "wrk").mkdir(exist_ok=True)
            if f.is_dir():
                shutil.copytree(f, outputs_dir / "wrk" / f.name, dirs_exist_ok=True)
            elif f.is_file():
                shutil.copyfile(f, outputs_dir / "wrk" / f.name)


# Its root certificate's folder on Windows, read as _keep_ca reads a container's (``_get``).
class _LocalCa:

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    # Returns: Its certificate and key as ZAP's -certfulldump wrote them, or None.
    def read(self) -> bytes | None:
        try:
            return (self.folder / CA_NAME).read_bytes()
        except OSError:
            return None


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: zaproxy_shim PLAN.json OUTPUTS_DIR", file=sys.stderr)
        sys.exit(1)
    plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if WINDOWS:
        sys.exit(serve_native(plan, Path(sys.argv[2])) if plan["mode"] in ("daemon", "proxy")
                 else run_native(plan, Path(sys.argv[2])))
    if plan["mode"] in ("daemon", "gui", "proxy"):
        sys.exit(serve(plan, Path(sys.argv[2])))
    sys.exit(run_scan(plan, Path(sys.argv[2])))

