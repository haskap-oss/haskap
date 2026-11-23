# harness/runtime/remote_access.py
# Purpose: The remote access setting (the HTTPS address other devices use) and the gateway configuration and check.
# Used by: harness.ui.server.
# Remote access: opening Haskap on the execution computer from another device's
# browser. The execution computer runs everything (conversations, runs, model calls,
# tools); another device needs only a browser. The UI server keeps listening on 127.0.0.1
# only; an HTTPS gateway on the execution computer (Caddy, or a reverse proxy already in
# use) terminates TLS and forwards to it. This module keeps the setting (off until turned
# on with the exact origin other devices will use), writes the Caddy configuration and
# checks the gateway. The enforcement is in harness.ui.server, which reads load() on every
# request: only a browser on the execution computer connected directly may turn it on or
# off, and while it is on the server also accepts that origin's host in Host (with a
# forwarding header, never from a sandboxed caller) and in Origin, besides loopback.
# Turning it on lets another device reach the sign-in, nothing more: every browser signs
# in with the account's password and an emailed code (harness.access).
# Not covered here: if the gateway runs on the execution computer, other devices see only
# a connection error while that computer is off; exposing the gateway to the internet is a
# separate decision this module does not take (the generated configuration aborts
# requests from outside Caddy's private_ranges).

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from harness.paths import config_dir


# Returns the setting's path, <settings folder>/remote-access.json.
def settings_path() -> Path:
    return config_dir() / "remote-access.json"


# The saved setting: whether remote access is on, the normalised origin (kept when off,
# for the page) and when it was turned on.
@dataclass(frozen=True)
class Remote:
    enabled: bool
    origin: str = ""
    enabled_at: float = 0.0

    # Returns the origin's host, or host:port for a port other than 443, as a browser sends it
    # in Host; "" without an origin.
    @property
    def netloc(self) -> str:
        if not self.origin:
            return ""
        u = urlsplit(self.origin)
        return u.hostname + (f":{u.port}" if u.port and u.port != 443 else "")


# Normalises an address other devices will use to https://host or https://host:port.
# Returns: The origin with a lowercase host and without :443.
# Errors: ValueError, with the reason, for a scheme other than https, a path, query,
#   fragment or user info, a loopback IP address, localhost, or a host that is neither an
#   IP address nor a host name.
# An IPv6 literal that is not loopback is accepted but returned without brackets, which
# does not parse again, so load() then reads the setting as off.
def normalise_origin(text: str) -> str:
    raw = (text or "").strip().rstrip("/")
    u = urlsplit(raw)
    if u.scheme != "https":
        raise ValueError("the address must start with https:// (remote access is HTTPS only)")
    if not u.hostname or u.path or u.query or u.fragment or u.username or u.password:
        raise ValueError("give only https://host or https://host:port, with no path")
    host = u.hostname
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback:
            raise ValueError("a loopback address cannot be reached from another computer")
    except ValueError as exc:
        if "loopback" in str(exc):
            raise
        if not re.match(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$",
                        host):
            raise ValueError(f"{host!r} is not a host name or IP address") from None
        if host == "localhost":
            raise ValueError("localhost cannot be reached from another computer") from None
    port = u.port
    return f"https://{host}" + (f":{port}" if port and port != 443 else "")


# Reads the saved setting.
# Returns: The setting; off (with the stored origin, when the file says off) when the file
#   is missing, unreadable, not JSON, has "enabled" other than exactly true (a string such as
#   "false", a number or null reads as off), or its origin no longer passes normalise_origin.
#   An enabled_at that is not a number reads as 0.
def load() -> Remote:
    from harness.runtime import private_json

    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Remote(enabled=False)
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return Remote(enabled=False, origin=str(raw.get("origin") or "") if isinstance(raw, dict) else "")
    try:
        origin = normalise_origin(str(raw.get("origin") or ""))
    except ValueError:
        return Remote(enabled=False)
    return Remote(enabled=True, origin=origin,
                  enabled_at=private_json.number(raw.get("enabled_at")))


# Writes the setting atomically: temporary file 0600 in the settings folder, then
# os.replace (not fsynced).
# Errors: OSError through mkdir, chmod, mkstemp, write or replace; the temporary file is
#   removed.
# Side effects: Creates the settings folder if missing and sets it to 0700.
def _write(data: dict) -> None:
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


# Turns remote access on for origin.
# Returns: load() after the write.
# Errors: ValueError through normalise_origin; OSError through _write.
def enable(origin: str) -> Remote:
    o = normalise_origin(origin)
    _write({"enabled": True, "origin": o, "enabled_at": time.time()})
    return load()


# Turns remote access off, keeping the last origin for the page.
# Returns: load() after the write.
# Errors: OSError through _write.
def disable() -> Remote:
    prev = load()
    _write({"enabled": False, "origin": prev.origin})
    return load()


# Returns addresses another device might use for this computer, each https with port: its
# mDNS name (<hostname>.local) when the name is plain, then its private, non-loopback IPv4
# addresses.
# Side effects: Resolves the host name locally and opens a UDP socket "connected" to
#   192.168.0.1:9 to learn the outgoing address; a UDP connect sends no packet.
def suggestions(port: int = 8443) -> list[str]:
    out = []
    name = socket.gethostname().split(".")[0].lower()
    if re.match(r"^[a-z0-9-]+$", name):
        out.append(f"https://{name}.local:{port}")
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    ips = {i[4][0] for i in infos}
    try:
        # The address this computer would use to reach a private network;
        # a UDP "connect" sends nothing.
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 9))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    for ip in sorted(ips):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback:
            out.append(f"https://{ip}:{port}")
    return out


# Returns a Caddyfile for the gateway on this computer.
# Returns: Configuration text for origin: Caddy's admin API off, HTTPS with Caddy's internal
#   certificate authority, requests from outside private_ranges aborted, a reverse proxy
#   to 127.0.0.1:upstream_port with health checks on /healthz, a 503 page of its own when
#   the UI does not answer, and access logs discarded. The health check marks Haskap down
#   only at its HEALTH_FAILS-th failed check (a check fails when /healthz does not answer
#   2xx within HEALTH_TIMEOUT), so one slow answer from a busy Haskap does not show the
#   503 page; one passing check marks it up again. Caddy counts failed checks since
#   Haskap was last marked up or down, not only checks in a row. The last line is a
#   checksum of the text above it (see deployed).
# Errors: ValueError through normalise_origin.
def caddyfile(origin: str, upstream_port: int) -> str:
    o = normalise_origin(origin)
    u = urlsplit(o)
    port = u.port or 443
    body = f"""# Haskap remote access gateway, generated for {o}.
# The execution computer runs Haskap on 127.0.0.1:{upstream_port}; this terminates HTTPS on port {port}.
{{
\tadmin off
}}

{o} {{
\ttls internal
\t# Private network addresses only. Exposing this to the internet is a
\t# separate decision: a public name, a certificate and port forwarding.
\t@outside not remote_ip private_ranges
\tabort @outside

\treverse_proxy 127.0.0.1:{upstream_port} {{
\t\thealth_uri /healthz
\t\thealth_interval {HEALTH_INTERVAL}
\t\thealth_timeout {HEALTH_TIMEOUT}
\t\thealth_fails {HEALTH_FAILS}
\t\t# The client's own address, not a list the client wrote: the sign-in limits key on it.
\t\theader_up X-Forwarded-For {{remote_host}}
\t}}
\thandle_errors 502 503 504 {{
\t\trespond "Haskap is not responding on the execution computer. If that computer is on, start Haskap again there; work already running on it is not affected by this page." 503
\t}}
\tlog {{
\t\toutput discard
\t}}
}}
"""
    return body + _MARK + _checksum(body) + "\n"


# Active health check of the generated gateway: how often, how long one check may take,
# and how many failed checks mark Haskap down.
HEALTH_INTERVAL = "10s"
HEALTH_TIMEOUT = "5s"
HEALTH_FAILS = 2

# The generated file's last line starts with _MARK and ends with _checksum of the text
# above it. A file whose checksum still matches was not edited after Haskap wrote it.
_MARK = "# Written by Haskap. Edit it and Haskap will not replace it. sha256:"


# Returns the sha256 hex digest of text (UTF-8).
def _checksum(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Returns the folder the gateway's Caddyfile is saved in: haskap-gateway in the home
# directory (paths.findable_home, so an isolated instance uses its own).
def gateway_dir() -> Path:
    from harness.paths import findable_home

    return findable_home() / "haskap-gateway"


# Returns what is saved as the gateway's Caddyfile, compared with caddyfile(origin,
#   upstream_port): {"path", "state"}; state is "absent" (no file), "current" (the same
#   text), "generated" (an older file Haskap wrote and nobody edited since; saving
#   replaces it) or "customised" (edited, or not written by Haskap; saving leaves it
#   untouched). An unreadable file counts as customised.
# Errors: ValueError through normalise_origin.
def deployed(origin: str, upstream_port: int) -> dict:
    path = gateway_dir() / "Caddyfile"
    want = caddyfile(origin, upstream_port)
    try:
        have = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"path": str(path), "state": "absent"}
    except (OSError, UnicodeDecodeError):
        return {"path": str(path), "state": "customised"}
    if have == want:
        return {"path": str(path), "state": "current"}
    body, sep, last = have.rstrip("\n").rpartition("\n")
    if sep and last.startswith(_MARK) and last[len(_MARK):] == _checksum(body + "\n"):
        return {"path": str(path), "state": "generated"}
    return {"path": str(path), "state": "customised"}


# Saves caddyfile(origin, upstream_port) as the gateway's Caddyfile unless the file there
# was customised (deployed): a customised file is never replaced.
# Returns: {"ok", "state", "path", "detail"}; state as deployed before saving; ok False
#   only for a customised file, with the words that say how to update it by hand.
# Errors: ValueError through normalise_origin; OSError through mkdir, mkstemp, write or
#   replace (the temporary file is removed).
# Side effects: Creates the folder if missing; writes the file atomically (0644, so the
#   gateway's container can read it).
def save_caddyfile(origin: str, upstream_port: int) -> dict:
    found = deployed(origin, upstream_port)
    path = Path(found["path"])
    restart = "Restart the gateway to use it: docker restart haskap-gateway"
    if found["state"] == "customised":
        return {"ok": False, **found,
                "detail": f"{path} was changed after Haskap wrote it (or Haskap did not write "
                          "it), so Haskap left it as it is. To update it, copy the changes you "
                          "want from the configuration shown here into that file, or move that "
                          f"file away and save again. {restart}."}
    if found["state"] == "current":
        return {"ok": True, **found, "detail": f"{path} is already this configuration."}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(caddyfile(origin, upstream_port))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    if found["state"] == "absent":
        return {"ok": True, **found, "detail": f"Saved as {path}."}
    return {"ok": True, **found, "detail": f"Updated {path}. {restart}."}


# Returns the docker run command line that starts Caddy with conf_dir as its read-only
# configuration, on the host network. It is shown to the person, not run here.
def docker_command(conf_dir: str) -> str:
    return ("docker run -d --name haskap-gateway --restart unless-stopped --network host "
            f"-v {conf_dir}:/etc/caddy:ro -v haskap_caddy_data:/data -v haskap_caddy_config:/config "
            "caddy:2")


# Checks from the execution computer, through the gateway, that it answers for origin and
# that Haskap answers behind it (GET <origin>/healthz).
# Inputs: ca_file is Caddy's root certificate; without it the certificate and host name
#   are not verified, and the result says so.
# Returns: {"ok", "verified", "detail"}; ok only when /healthz returned a JSON object with a
#   true "ok". An answer that is not a JSON object (in its first 4096 bytes) says that the
#   gateway did not answer with Haskap. An unreadable ca_file, HTTP errors, certificate
#   failures (also when urllib wraps them in URLError) and network failures are returned,
#   not raised.
# Errors: ValueError through normalise_origin.
# Side effects: One HTTPS request, sent wherever the name resolves from this computer.
def check_gateway(origin: str, ca_file: str = "", timeout: float = 8.0) -> dict:
    o = normalise_origin(origin)
    verified = bool(ca_file)
    try:
        ctx = ssl.create_default_context(cafile=ca_file or None)
    except (OSError, ValueError) as exc:
        return {"ok": False, "verified": False,
                "detail": f"The certificate file {ca_file} could not be read ({exc})."}
    if not ca_file:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    u = urlsplit(o)
    req = urllib.request.Request(o + "/healthz", method="GET")
    # Requested from the execution computer: the name is resolved here, as
    # another device would resolve it, and the request goes wherever it
    # leads (normally this computer's own gateway).
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            raw = r.read(4096)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = None
        ok = isinstance(body, dict) and bool(body.get("ok"))
        return {"ok": ok, "verified": verified,
                "detail": ("The gateway answered for " + o + " and Haskap is running behind it."
                           if ok else "The gateway answered, but not with Haskap.")
                          + ("" if verified else " The certificate was not verified from the execution computer.")}
    except urllib.error.HTTPError as exc:
        if exc.code in (502, 503, 504):
            return {"ok": False, "verified": verified,
                    "detail": f"The gateway is running for {o}, but Haskap did not answer it (HTTP {exc.code})."}
        return {"ok": False, "verified": verified, "detail": f"The gateway answered HTTP {exc.code}."}
    except ssl.SSLError as exc:
        return {"ok": False, "verified": verified,
                "detail": f"The gateway's certificate was not accepted ({exc.reason or exc})."}
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError):
            return {"ok": False, "verified": verified,
                    "detail": f"The gateway's certificate was not accepted ({reason.reason or reason})."}
        return {"ok": False, "verified": verified,
                "detail": f"Nothing answered at {u.hostname}:{u.port or 443} ({reason}). Start the "
                          "gateway, or check the address."}
