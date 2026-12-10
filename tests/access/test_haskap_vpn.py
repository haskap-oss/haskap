# tests/access/test_haskap_vpn.py
# Purpose: Checks Haskap's own WireGuard (harness.runtime.haskap_vpn): the server's and a device's
#   configurations (each device only its own address, its tunnel only Haskap), devices added and
#   revoked, the home's public address, the router asked over UPnP (a stand-in router), and the
#   routes that turn it on, open the router and give a device its tunnel with its certificate.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No container starts here: docker is not called (its state is stood in for). The real WireGuard,
# with a stand-in phone in a container of its own, was checked by hand against Docker.

from __future__ import annotations

import http.server
import json
import threading
import urllib.request

import pytest

from harness.runtime import haskap_vpn, remote_access


@pytest.fixture
def no_docker(monkeypatch):
    box = {"state": "absent", "calls": []}
    monkeypatch.setattr(haskap_vpn, "container_state", lambda: box["state"])
    monkeypatch.setattr(haskap_vpn, "reload", lambda: box["calls"].append("reload") or (0, ""))
    monkeypatch.setattr(haskap_vpn, "qr_svg", lambda text: "data:image/svg+xml;base64,AAAA")
    return box


# Checks keys: a WireGuard key pair is 32 bytes each in base64, and the public key follows from
# the private one.
def test_keys_are_wireguard_keys():
    import base64

    private, public = haskap_vpn.keypair()
    assert len(base64.b64decode(private)) == 32 and len(base64.b64decode(public)) == 32
    assert haskap_vpn.public_of(private) == public


# Checks devices: each gets the next address and a configuration whose tunnel carries only Haskap
# (AllowedIPs the server's address), reaching the home's public address once known; the server
# allows each device only its own address; a revoked device's peer is gone; the settings are 0600.
def test_devices_get_their_own_address_and_a_tunnel_to_haskap_only(no_docker):
    phone = haskap_vpn.add_peer("Phone", "cert1")
    assert phone["qr"].startswith("data:image/svg+xml;base64,")
    assert "Address = 10.77.0.2/32" in phone["config"]
    assert "AllowedIPs = 10.77.0.1/32" in phone["config"] and "Endpoint" not in phone["config"]
    haskap_vpn.set_endpoint("203.0.113.7")
    laptop = haskap_vpn.add_peer("Laptop", "cert2")
    assert "Address = 10.77.0.3/32" in laptop["config"] and "Endpoint = 203.0.113.7:51820" in laptop["config"]
    conf = (haskap_vpn.conf_dir() / f"{haskap_vpn.IFACE}.conf").read_text()
    assert "ListenPort = 51820" in conf and "Address = 10.77.0.1/24" in conf
    # A tunnel reaches only the gateway's port: answers, that port, then nothing else.
    assert ("PostUp = iptables -A INPUT -i haskap-wg -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; "
            "iptables -A INPUT -i haskap-wg -p tcp --dport 8443 -j ACCEPT; iptables -A INPUT -i haskap-wg -j DROP") in conf
    assert "PostDown = iptables -D INPUT -i haskap-wg" in conf
    assert "AllowedIPs = 10.77.0.2/32" in conf and "AllowedIPs = 10.77.0.3/32" in conf
    assert (haskap_vpn.conf_dir() / f"{haskap_vpn.IFACE}.conf").stat().st_mode & 0o777 == 0o600
    assert haskap_vpn.settings_path().stat().st_mode & 0o777 == 0o600
    device_key = phone["config"].split("PrivateKey = ")[1].split("\n")[0]
    assert device_key not in haskap_vpn.settings_path().read_text(), "a device's key is kept nowhere"
    assert haskap_vpn.remove_peer("cert1") and not haskap_vpn.remove_peer("cert1")
    conf = (haskap_vpn.conf_dir() / f"{haskap_vpn.IFACE}.conf").read_text()
    assert "10.77.0.2/32" not in conf and "10.77.0.3/32" in conf
    with pytest.raises(ValueError):
        haskap_vpn.set_endpoint("http://evil/x")


# Checks the container's arguments: the host's network, NET_ADMIN only, the configuration
# read-only, restarted by Docker, the pinned image.
def test_the_container_is_narrow():
    args = haskap_vpn.docker_args()
    assert args[:2] == ["run", "-d"] and "--network" in args and args[args.index("--network") + 1] == "host"
    assert args.count("--cap-add") == 1 and args[args.index("--cap-add") + 1] == "NET_ADMIN"
    assert "--privileged" not in args and f"{haskap_vpn.conf_dir()}:/haskap:ro" in args
    assert haskap_vpn.IMAGE.startswith("lscr.io/linuxserver/wireguard@sha256:")


# A stand-in router: answers its description and the two UPnP actions, recording them; its public
# address is the class's "public".
class _Router(http.server.BaseHTTPRequestHandler):
    public = "203.0.113.7"
    seen: list = []

    def do_GET(self):
        body = ("<root><device><serviceList><service>"
                "<serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>"
                "<controlURL>/ctl</controlURL></service></serviceList></device></root>").encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"])).decode()
        action = self.headers["SOAPAction"].split("#")[1].strip('"')
        _Router.seen.append((action, data))
        body = f"<NewExternalIPAddress>{_Router.public}</NewExternalIPAddress>" if action == "GetExternalIPAddress" else ""
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def router(monkeypatch):
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Router)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(haskap_vpn, "_find_router", lambda timeout=3.0: f"http://127.0.0.1:{srv.server_address[1]}/desc.xml")
    _Router.seen, _Router.public = [], "203.0.113.7"
    yield _Router
    srv.shutdown()
    srv.server_close()


# Checks the router over UPnP: its public address becomes the endpoint and UDP 51820 is sent to
# this computer; a public address the provider shares (carrier-grade NAT) is said so, and nothing
# is opened; no router answering is said too.
def test_the_router_opens_the_port_or_says_why_not(no_docker, router, monkeypatch):
    got = haskap_vpn.open_router("192.168.1.20")
    assert got["ok"] and got["public"] == "203.0.113.7" and haskap_vpn.state()["endpoint"] == "203.0.113.7"
    add = next(d for a, d in router.seen if a == "AddPortMapping")
    assert "<NewExternalPort>51820</NewExternalPort>" in add and "<NewProtocol>UDP</NewProtocol>" in add
    assert "<NewInternalClient>192.168.1.20</NewInternalClient>" in add
    router.public, router.seen = "100.72.1.9", []
    got = haskap_vpn.open_router("192.168.1.20")
    assert not got["ok"] and got["state"] == "shared" and "shares one public address" in got["detail"]
    assert not any(a == "AddPortMapping" for a, _ in router.seen), "nothing opened behind shared NAT"
    monkeypatch.setattr(haskap_vpn, "_find_router", lambda timeout=3.0: "")
    assert haskap_vpn.open_router("192.168.1.20")["state"] == "no_upnp"


# Checks the routes: only a browser on this computer may turn it on; on, the gateway answers at
# its address too (from anywhere); a device made then gets its tunnel (shown once) beside its file,
# and revoking the device removes the tunnel; the router's answer comes back.
def test_the_routes_turn_it_on_and_give_devices_a_tunnel(journey, monkeypatch, tmp_path, no_docker, router):
    from tests.access.test_remote_access import ORIGIN, _fake_docker, _local_session, _pc2_session, _req

    _fake_docker(tmp_path, monkeypatch)
    sid = _local_session(journey)
    status, r = _req(journey, "POST", "/api/access/vpn", body={"on": True}, session=_pc2_session(journey), gateway=True)
    assert status == 403
    _req(journey, "POST", "/api/access/start", body={"origin": ORIGIN}, session=sid)
    monkeypatch.setattr(haskap_vpn, "start", lambda wait=30.0, gateway_port=8443: (no_docker.__setitem__("state", "running"),
                        haskap_vpn._save({**haskap_vpn._load(), "on": True}), {"ok": True, "detail": ""})[2])
    monkeypatch.setattr(remote_access, "vpns", lambda: [{"name": "WireGuard", "interface": "haskap-wg", "address": "10.77.0.1"}])
    status, r = _req(journey, "POST", "/api/access/vpn", body={"on": True}, session=sid)
    assert r["ok"] and r["gateway"]["anywhere"] and r["gateway"]["extra"] == ["https://10.77.0.1:8443"], r
    assert r["gateway"]["haskap_vpn"]["on"] and r["gateway"]["haskap_vpn"]["running"]
    status, r = _req(journey, "POST", "/api/access/device-cert", body={"name": "Phone", "kind": "android"}, session=sid)
    assert r["ok"] and "AllowedIPs = 10.77.0.1/32" in r["wireguard"]["config"] and r["wireguard"]["qr"], r
    status, r2 = _req(journey, "POST", "/api/access/vpn/router", session=sid)
    assert r2["ok"] and r2["router"]["public"] == "203.0.113.7" and r2["gateway"]["haskap_vpn"]["endpoint"] == "203.0.113.7"
    status, _ = _req(journey, "POST", "/api/access/device-cert/revoke", body={"id": r["cert"]["id"]}, session=sid)
    assert "10.77.0.2/32" not in (haskap_vpn.conf_dir() / f"{haskap_vpn.IFACE}.conf").read_text()
