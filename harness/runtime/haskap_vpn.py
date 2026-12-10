# harness/runtime/haskap_vpn.py
# Purpose: Haskap's own WireGuard, for opening Haskap from anywhere when this computer is on no VPN
#   of the person's: a WireGuard server in a container on this computer that reaches only Haskap's
#   gateway, a peer (key pair and address) for each device, a QR code of a device's WireGuard
#   configuration for the WireGuard app, and opening its port on the router on request (UPnP).
# Used by: harness.ui.server (Settings, Access & devices: From anywhere, Add a device, Revoke).
#
# How it is safe: WireGuard answers nothing to a packet without a known peer's key, so the open
# port shows nothing to a scan. A device's tunnel carries only SERVER_IP (its AllowedIPs, on both
# sides), and firewall rules on IFACE let it reach only the gateway's port there (_guard_rules),
# where the gateway still asks for the device's certificate and the owner signs in. Haskap
# opens the router's port only when the person presses the button, and never anything else.
# Not covered here: a router without UPnP, or an internet provider that shares one public address
# between customers (carrier-grade NAT), cannot be reached from outside at all; the page says so.

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from harness.paths import config_dir

# The WireGuard image (wg, wg-quick and qrencode), pinned by digest.
# https://github.com/linuxserver/docker-wireguard
IMAGE = ("lscr.io/linuxserver/wireguard@sha256:"
         "46c207bbe7dfaec357eba677f9a636df0f0619a692323a88ba077f803328235c")
CONTAINER = "haskap-vpn"
# The interface's name (wg-quick names it after the file); remote_access.vpns finds it by it.
IFACE = "haskap-wg"
PORT = 51820
NET = ipaddress.ip_network("10.77.0.0/24")
SERVER_IP = "10.77.0.1"
KEEPALIVE = 25


# Returns: the settings file (0600): the server's private key, the public address, the peers.
def settings_path() -> Path:
    return config_dir() / "haskap-vpn.json"


# Returns: the folder the container reads its configuration from (0700, the file in it 0600).
def conf_dir() -> Path:
    from harness.runtime import remote_access

    return remote_access.gateway_dir() / "vpn"


# Returns: (private, public) WireGuard keys, base64 (Curve25519, as `wg genkey | wg pubkey`).
def keypair() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import x25519

    key = x25519.X25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                            serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode(), base64.b64encode(pub).decode()


# Returns: the public key of private (base64).
def public_of(private: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import x25519

    key = x25519.X25519PrivateKey.from_private_bytes(base64.b64decode(private))
    return base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


# Returns: the saved settings ({"on", "private", "endpoint", "peers"}), with a server key made
#   on first use (not saved until _save).
def _load() -> dict:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    peers = [p for p in data.get("peers") or [] if isinstance(p, dict) and p.get("public")]
    private = str(data.get("private") or "")
    if not private:
        private, _ = keypair()
    try:
        gport = int(data.get("gateway_port") or 8443)
    except (TypeError, ValueError):
        gport = 8443
    return {"on": data.get("on") is True, "private": private,
            "endpoint": str(data.get("endpoint") or ""), "peers": peers, "gateway_port": gport}


# Saves data atomically, 0600, in the settings folder (0700).
def _save(data: dict) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Returns: the iptables rules (each "-A ..." / "-D ..." part after the verb) that let a device's
#   tunnel reach only the gateway's TCP port on this computer: answers to what this computer sent,
#   then that port, then nothing else that comes in on IFACE.
def _guard_rules(gateway_port: int) -> list[str]:
    return [f"INPUT -i {IFACE} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
            f"INPUT -i {IFACE} -p tcp --dport {int(gateway_port)} -j ACCEPT",
            f"INPUT -i {IFACE} -j DROP"]


# Returns: the server's wg-quick configuration for data: its key and address, the firewall rules
#   that keep a device's tunnel to the gateway's port (gateway_port) while the interface is up, and
#   one peer per device, each allowed only its own address.
def server_conf(data: dict, gateway_port: int = 8443) -> str:
    rules = _guard_rules(gateway_port)
    up = "; ".join(f"iptables -A {r}" for r in rules)
    down = "; ".join(f"iptables -D {r}" for r in rules)
    lines = ["# Haskap's WireGuard. Written by Haskap; it is made again when a device is added or",
             "# revoked.", "[Interface]", f"PrivateKey = {data['private']}",
             f"Address = {SERVER_IP}/{NET.prefixlen}", f"ListenPort = {PORT}",
             "# A device's tunnel reaches only the gateway's port on this computer.",
             f"PostUp = {up}", f"PostDown = {down}", ""]
    for p in data["peers"]:
        lines += [f"# {p.get('name', '')}", "[Peer]", f"PublicKey = {p['public']}",
                  f"AllowedIPs = {p['ip']}/32", ""]
    return "\n".join(lines)


# Writes server_conf(data) to conf_dir()/IFACE.conf, 0600 (the container reads it as root), for
# the gateway port saved in data.
def _write_conf(data: dict) -> Path:
    folder = conf_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / f"{IFACE}.conf"
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(server_conf(data, int(data.get("gateway_port") or 8443)))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


# Runs docker with args (see remote_access._docker).
def _docker(args: list[str], timeout: float, stdin: str | None = None) -> tuple[int, str]:
    from harness.runtime.run_env import subprocess_env

    docker = shutil.which("docker")
    if not docker:
        return 127, "docker is not installed"
    try:
        done = subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout,
                              input=stdin, env=subprocess_env(), check=False)
    except subprocess.TimeoutExpired:
        return 124, f"docker {args[0]} took longer than {int(timeout)} seconds"
    except OSError as exc:
        return 126, str(exc)
    return done.returncode, (done.stdout if done.returncode == 0 else (done.stderr or done.stdout)).strip()


# Returns: the container's state: "running", "stopped", "absent" or "no_docker".
def container_state() -> str:
    if not shutil.which("docker"):
        return "no_docker"
    code, said = _docker(["inspect", "-f", "{{.State.Running}}", CONTAINER], 20)
    if code != 0:
        return "absent"
    return "running" if said == "true" else "stopped"


# Returns: the docker run arguments for the container: on the host's network (so its interface,
#   SERVER_IP, is this computer's and the gateway answers there), allowed to make that interface
#   (NET_ADMIN only), reading conf_dir() read-only, restarted by Docker until stopped. It brings
#   the interface up, keeps it while it runs, and takes it down when stopped.
def docker_args() -> list[str]:
    conf = f"/haskap/{IFACE}.conf"
    script = (f"wg-quick up {conf} || exit 1; "
              f"trap 'wg-quick down {conf}; exit 0' TERM INT; "
              "while :; do sleep 3600 & wait $!; done")
    return ["run", "-d", "--name", CONTAINER, "--restart", "unless-stopped", "--network", "host",
            "--cap-add", "NET_ADMIN", "-v", f"{conf_dir()}:/haskap:ro", "--entrypoint", "/bin/sh",
            IMAGE, "-c", script]


# Returns: Haskap's WireGuard for the page: {"on", "running", "address", "port", "endpoint",
#   "devices"} (devices: how many peers).
def state() -> dict:
    data = _load()
    running = container_state() == "running" if data["on"] else False
    return {"on": data["on"], "running": running, "address": SERVER_IP, "port": PORT,
            "endpoint": data["endpoint"], "devices": len(data["peers"])}


# Turns Haskap's WireGuard on for the gateway's port gateway_port: saves its settings, writes its
# configuration and starts its container (made when there is none, started when stopped,
# restarted when running so its firewall rules follow the port), then waits for its interface.
# Returns: {"ok", "detail"}.
def start(wait: float = 30.0, gateway_port: int = 8443) -> dict:
    if container_state() == "no_docker":
        return {"ok": False, "detail": "Docker is not on this computer. Install Docker, then try again."}
    data = _load()
    data["on"] = True
    data["gateway_port"] = int(gateway_port)
    _save(data)
    _write_conf(data)
    state_now = container_state()
    if state_now == "absent":
        code, said = _docker(docker_args(), 600)
    elif state_now == "stopped":
        code, said = _docker(["start", CONTAINER], 60)
    else:
        code, said = _docker(["restart", "-t", "10", CONTAINER], 60)
    if code != 0:
        return {"ok": False, "detail": f"Haskap's WireGuard did not start ({said[:300]})."}
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if _has_interface():
            return {"ok": True, "detail": ""}
        time.sleep(0.5)
    _, logs = _docker(["logs", "--tail", "5", CONTAINER], 20)
    return {"ok": False, "detail": f"Haskap's WireGuard did not come up ({logs[-300:]})."}


# Returns: whether this computer has IFACE with SERVER_IP.
def _has_interface() -> bool:
    from harness.runtime import remote_access

    return any(v["interface"] == IFACE and v["address"] == SERVER_IP for v in remote_access.vpns())


# Loads the peers again in the running container, without dropping the tunnels of the others.
# Returns: (returncode, what docker said).
def reload() -> tuple[int, str]:
    conf = f"/haskap/{IFACE}.conf"
    return _docker(["exec", CONTAINER, "sh", "-c",
                    f"wg-quick strip {conf} > /tmp/haskap-wg.strip && wg syncconf {IFACE} /tmp/haskap-wg.strip"], 30)


# Turns Haskap's WireGuard off: stops its container (its interface goes down) and keeps the keys,
# so devices work again when it is turned on.
# Returns: {"ok", "detail"}.
def stop() -> dict:
    data = _load()
    data["on"] = False
    _save(data)
    if container_state() != "running":
        return {"ok": True, "detail": ""}
    code, said = _docker(["stop", "-t", "10", CONTAINER], 60)
    return {"ok": code == 0, "detail": "" if code == 0 else f"Haskap's WireGuard did not stop ({said[:300]})."}


# Sets the address devices reach this computer's WireGuard at from outside (the home's public IP
# address or a name for it), "" to forget it.
# Errors: ValueError for anything but a host name or an IP address.
def set_endpoint(endpoint: str) -> str:
    text = (endpoint or "").strip().lower()
    if text:
        try:
            ipaddress.ip_address(text)
        except ValueError:
            if not re.match(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$", text):
                raise ValueError("give the public IP address or host name only") from None
    data = _load()
    data["endpoint"] = text
    _save(data)
    return text


# Adds a peer for the device named name (its certificate's id cert): a new key pair and the next
# free address, saved and loaded into the running container.
# Returns: {"config", "qr"}: the device's WireGuard configuration (its private key is in it, and
#   kept nowhere else) and a QR code of it as an SVG data URL, or "" when none could be drawn.
def add_peer(name: str, cert: str) -> dict:
    data = _load()
    used = {p["ip"] for p in data["peers"]}
    ip = next(str(h) for h in NET.hosts() if str(h) != SERVER_IP and str(h) not in used)
    private, public = keypair()
    data["peers"].append({"id": cert, "name": name, "public": public, "ip": ip, "made": time.time()})
    _save(data)
    _write_conf(data)
    if container_state() == "running":
        reload()
    config = device_conf(private, ip, data)
    return {"config": config, "qr": qr_svg(config)}


# Returns: a device's wg-quick configuration: its key and address, and this computer as its one
#   peer, reached at the endpoint (when known) and allowed only SERVER_IP, so the tunnel carries
#   nothing but Haskap.
def device_conf(private: str, ip: str, data: dict) -> str:
    lines = ["[Interface]", f"PrivateKey = {private}", f"Address = {ip}/32", "", "[Peer]",
             f"PublicKey = {public_of(data['private'])}", f"AllowedIPs = {SERVER_IP}/32",
             f"PersistentKeepalive = {KEEPALIVE}"]
    if data["endpoint"]:
        host = data["endpoint"]
        lines.append(f"Endpoint = {'[' + host + ']' if ':' in host else host}:{PORT}")
    return "\n".join(lines) + "\n"


# Removes the peer of certificate cert (a revoked device), when there is one.
# Returns: whether one was removed.
def remove_peer(cert: str) -> bool:
    data = _load()
    keep = [p for p in data["peers"] if p.get("id") != cert]
    if len(keep) == len(data["peers"]):
        return False
    data["peers"] = keep
    _save(data)
    _write_conf(data)
    if container_state() == "running":
        reload()
    return True


# Returns: text as a QR code, an SVG data URL drawn by qrencode in the WireGuard image, or "".
def qr_svg(text: str) -> str:
    code, svg = _docker(["run", "--rm", "-i", "--network", "none", "--entrypoint", "qrencode",
                         IMAGE, "-t", "SVG", "-o", "-", "-m", "2"], 60, stdin=text)
    if code != 0 or "<svg" not in svg:
        return ""
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


# --------------------------------------------------------------- the router (UPnP)

_SSDP = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
         "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n")
_WAN = ("urn:schemas-upnp-org:service:WANIPConnection:1", "urn:schemas-upnp-org:service:WANIPConnection:2",
        "urn:schemas-upnp-org:service:WANPPPConnection:1")


# Returns: the router's description address from an SSDP search on this network, or "" when no
#   router answered (UPnP off). Only an http address at a private IP address is taken.
def _find_router(timeout: float = 3.0) -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(timeout)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.sendto(_SSDP.encode(), ("239.255.255.250", 1900))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                raw, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            found = re.search(rb"(?im)^location:\s*(http://[^\s]+)", raw)
            if not found:
                continue
            url = found.group(1).decode("ascii", "replace")
            host = urllib.parse.urlparse(url).hostname or ""
            try:
                if ipaddress.ip_address(host).is_private:
                    return url
            except ValueError:
                continue
    except OSError:
        return ""
    finally:
        sock.close()
    return ""


# Returns: (control URL, service type) of the router's WAN connection service at description
#   address url, or ("", "") when it has none. The description is read as text, at most 64 KiB.
def _wan_service(url: str) -> tuple[str, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            text = r.read(65536).decode("utf-8", "replace")
    except (OSError, urllib.error.URLError, ValueError):
        return "", ""
    for block in re.findall(r"(?is)<service>(.*?)</service>", text):
        kind = re.search(r"(?is)<serviceType>\s*([^<]+?)\s*</serviceType>", block)
        ctl = re.search(r"(?is)<controlURL>\s*([^<]+?)\s*</controlURL>", block)
        if kind and ctl and kind.group(1) in _WAN:
            return urllib.parse.urljoin(url, ctl.group(1)), kind.group(1)
    return "", ""


# Sends one SOAP action to the router's control URL with args.
# Returns: the answer's text (at most 64 KiB), or raises OSError / urllib errors.
def _soap(ctl: str, kind: str, action: str, args: dict) -> str:
    body = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    envelope = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{kind}">{body}</u:{action}></s:Body></s:Envelope>')
    req = urllib.request.Request(ctl, data=envelope.encode(), method="POST", headers={
        "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{kind}#{action}"'})
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.read(65536).decode("utf-8", "replace")


# Returns: whether address is one only another network inside the internet provider's sees
#   (private, or carrier-grade NAT's 100.64.0.0/10): then nothing outside can reach this home.
def shared_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                        "100.64.0.0/10")) if ip.version == 4 else False


# Asks the router (UPnP) to send UDP PORT to lan_ip, and for its public address.
# Returns: {"ok", "state", "public", "detail"}; state "opened", "no_upnp" (no router answered, or
#   it refused), or "shared" (the router's own public address is private or carrier-grade NAT: the
#   internet provider shares one address between customers, so nothing outside reaches it). On
#   "opened" the public address becomes the endpoint (set_endpoint).
# Side effects: An SSDP search on this network; HTTP requests to the router only.
def open_router(lan_ip: str) -> dict:
    url = _find_router()
    ctl, kind = _wan_service(url) if url else ("", "")
    if not ctl:
        return {"ok": False, "state": "no_upnp", "public": "",
                "detail": "The router did not answer. Its UPnP may be off: forward the port by hand."}
    try:
        got = _soap(ctl, kind, "GetExternalIPAddress", {})
        public = (re.search(r"(?is)<NewExternalIPAddress>\s*([^<]*?)\s*</NewExternalIPAddress>", got) or [None, ""])[1]
        if shared_address(public):
            return {"ok": False, "state": "shared", "public": public,
                    "detail": "Your internet provider shares one public address between customers, "
                              "so devices outside cannot reach this computer."}
        _soap(ctl, kind, "AddPortMapping", {
            "NewRemoteHost": "", "NewExternalPort": PORT, "NewProtocol": "UDP",
            "NewInternalPort": PORT, "NewInternalClient": lan_ip, "NewEnabled": 1,
            "NewPortMappingDescription": "Haskap WireGuard", "NewLeaseDuration": 0})
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return {"ok": False, "state": "no_upnp", "public": "",
                "detail": f"The router refused ({exc}). Forward the port by hand."}
    if public:
        set_endpoint(public)
    return {"ok": True, "state": "opened", "public": public, "detail": ""}
