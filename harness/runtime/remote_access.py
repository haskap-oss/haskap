# harness/runtime/remote_access.py
# Purpose: The remote access setting (the HTTPS address other devices use) and the gateway configuration, its device-certificate trust files, reload and check.
# Used by: harness.ui.server, harness.access.commands.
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
# The gateway requires a device certificate (mutual TLS): a browser without one of Haskap's
# device certificates (harness.access.device_certs) fails the TLS handshake and reaches nothing,
# not even the sign-in. With one, it reaches the sign-in, nothing more: every browser signs in
# with the account's password and an emailed code (harness.access).
# Not covered here: if the gateway runs on the execution computer, other devices see only
# a connection error while that computer is off; exposing the gateway to the internet is a
# separate decision this module does not take (the generated configuration aborts
# requests from outside Caddy's private_ranges).
# Not ready yet (READY): it has not been tested on a real phone or over a real VPN app, so it is off
# for everyone. While it is, load() says off whatever was saved, nothing turns it on, no device
# certificate is made, and a gateway a version before this started is stopped (close). To test it,
# start Haskap with HASKAP_TRY_REMOTE_ACCESS=1.

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from harness.paths import config_dir
from harness.runtime import file_lock
from harness.ui.words import tr

# Whether another device may open Haskap (the page says the same: OTHER_DEVICES in
# harness/ui/index.html), and what the environment sets to 1 to test it before that.
READY = False
TRY_ENV = "HASKAP_TRY_REMOTE_ACCESS"


# Returns: whether another device may open Haskap: READY, or being tested (TRY_ENV).
def offered() -> bool:
    return READY or os.environ.get(TRY_ENV) == "1"


# Returns: why another device cannot open Haskap yet, in the page's language ("" when it can).
def not_ready() -> str:
    return "" if offered() else tr("Not ready yet: opening Haskap from another device comes once it "
                                   "has been tested on real phones and computers.")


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
    # From anywhere: the addresses this computer has on a private network (VPN) the person's
    # devices also use, each https on the origin's port; "anywhere" is the switch.
    extra: tuple[str, ...] = ()
    anywhere: bool = False

    # Returns: every address another device may open: the origin, then the extra ones.
    @property
    def origins(self) -> tuple[str, ...]:
        return tuple(o for o in (self.origin, *self.extra) if o)

    # Returns: each of origins as a browser sends it in Host (host, or host:port).
    @property
    def netlocs(self) -> tuple[str, ...]:
        out = []
        for o in self.origins:
            u = urlsplit(o)
            out.append(u.hostname + (f":{u.port}" if u.port and u.port != 443 else ""))
        return tuple(out)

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
# Returns: The setting; off while it is not offered, and (with the stored origin) when the file
#   says off; also off when the file
#   is missing, unreadable, not JSON, has "enabled" other than exactly true (a string such as
#   "false", a number or null reads as off), or its origin no longer passes normalise_origin.
#   An enabled_at that is not a number reads as 0.
def load() -> Remote:
    from harness.runtime import private_json

    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Remote(enabled=False)
    if not isinstance(raw, dict) or raw.get("enabled") is not True or not offered():
        return Remote(enabled=False, origin=str(raw.get("origin") or "") if isinstance(raw, dict) else "")
    try:
        origin = normalise_origin(str(raw.get("origin") or ""))
    except ValueError:
        return Remote(enabled=False)
    extra = []
    for x in raw.get("extra") or [] if isinstance(raw.get("extra"), list) else []:
        try:
            extra.append(normalise_origin(str(x)))
        except ValueError:
            continue
    return Remote(enabled=True, origin=origin,
                  enabled_at=private_json.number(raw.get("enabled_at")),
                  extra=tuple(dict.fromkeys(x for x in extra if x != origin)),
                  anywhere=raw.get("anywhere") is True)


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
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Turns remote access on for origin, and the extra addresses (from anywhere, with anywhere).
# Returns: load() after the write.
# Errors: ValueError while it is not offered (not_ready), through normalise_origin, and for an
#   owner without sign-in (harness.access.owner): a device could not sign in; OSError through _write.
def enable(origin: str, extra: list[str] | tuple[str, ...] = (), anywhere: bool = False) -> Remote:
    from harness.access import owner

    if not offered():
        raise ValueError(not_ready())
    current = owner.load()
    if current is not None and current.local:
        raise ValueError(tr("Add sign-in first: another device signs in with your email address, "
                            "your password and an emailed code."))
    o = normalise_origin(origin)
    more = [normalise_origin(x) for x in extra]
    _write({"enabled": True, "origin": o, "enabled_at": time.time(), "extra": more,
            "anywhere": bool(anywhere)})
    return load()


# Turns remote access off, keeping the last origin for the page.
# Returns: load() after the write.
# Errors: OSError through _write.
def disable() -> Remote:
    prev = load()
    _write({"enabled": False, "origin": prev.origin, "anywhere": prev.anywhere})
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
#   certificate authority, a device certificate required of every browser (client_auth, below),
#   requests from outside private_ranges aborted, a reverse proxy to 127.0.0.1:upstream_port
#   that passes the device certificate's SHA-256 on (CERT_HEADER) and health checks on
#   /healthz, a 503 page of its own when the UI does not answer, and access logs discarded.
#   The health check marks Haskap down only at its HEALTH_FAILS-th failed check (a check fails
#   when /healthz does not answer 2xx within HEALTH_TIMEOUT), so one slow answer from a busy
#   Haskap does not show the 503 page; one passing check marks it up again. Caddy counts failed
#   checks since Haskap was last marked up or down, not only checks in a row. The last line is a
#   checksum of the text above it (see deployed).
# Client certificates (Caddy 2.11, the caddy:2 image docker_command runs; documented at
#   https://caddyserver.com/docs/caddyfile/directives/tls#client_auth): mode require_and_verify
#   makes the TLS handshake fail without a certificate that chains to the trust pool, here only
#   Haskap's device authority (trust_pool file); the leaf verifier then accepts only a
#   certificate on the pinned list (verifier leaf, loader file), so revoking one device is taking
#   it off that list and restarting the gateway (apply_device_change). Caddy has no CRL check
#   (the docs leave revocation to a custom verifier module), and trusted_leaf_cert(_file) is
#   deprecated in favour of the leaf verifier.
#   Caddy chooses the TLS settings by the name the browser sends (SNI), and a browser sends
#   none for an IP address (RFC 6066, section 3), so default_sni makes the settings with
#   client_auth also cover a handshake without a name; a handshake for any other name finds no
#   certificate and fails. Because client auth is configured, Caddy also requires the name sent
#   to equal the Host header (strict_sni_host, 421 otherwise); for an IP address that can never
#   hold (no name is sent), so for an IP origin it is turned off: every handshake that succeeds
#   has passed client_auth either way.
#   https://caddyserver.com/docs/caddyfile/options#default-sni
#   https://caddyserver.com/docs/caddyfile/options#strict-sni-host
# Errors: ValueError through normalise_origin.
def caddyfile(origin: str, upstream_port: int, extra: list[str] | tuple[str, ...] = ()) -> str:
    o = normalise_origin(origin)
    u = urlsplit(o)
    port = u.port or 443
    sites = list(dict.fromkeys([o, *(normalise_origin(x) for x in extra)]))
    strict = ""
    for x in sites:
        try:
            ipaddress.ip_address(urlsplit(x).hostname)
            strict = ("\tservers {\n\t\t# A browser sends no server name for an IP address.\n"
                      "\t\tstrict_sni_host insecure_off\n\t}\n")
        except ValueError:
            continue
    body = f"""# Haskap remote access gateway, generated for {", ".join(sites)}.
# The execution computer runs Haskap on 127.0.0.1:{upstream_port}; this terminates HTTPS on port {port}.
{{
\tadmin off
\t# A handshake without a server name gets this site's settings, client_auth included.
\tdefault_sni {u.hostname}
{strict}}}

{", ".join(sites)} {{
\t# Haskap's own certificate for every address above, signed by Haskap's gateway authority,
\t# which may vouch only for private network addresses and local names (its name
\t# constraints), so a device that trusts it trusts nothing else through it.
\ttls {CONTAINER_DIR}/{SERVER_CERT_FILE} {CONTAINER_DIR}/{SERVER_KEY_FILE} {{
\t\t# Every browser must show one of Haskap's device certificates (Settings >
\t\t# Access & devices); without one the TLS handshake fails and nothing answers.
\t\t# https://caddyserver.com/docs/caddyfile/directives/tls#client_auth
\t\tclient_auth {{
\t\t\tmode require_and_verify
\t\t\ttrust_pool file {CONTAINER_DIR}/{CLIENT_CA_FILE}
\t\t\tverifier leaf {{
\t\t\t\tfile {CONTAINER_DIR}/{DEVICES_FILE}
\t\t\t}}
\t\t}}
\t}}
\t# Private network addresses only (with 100.64.0.0/10, where VPNs such as Tailscale put
\t# devices). Exposing this to the internet is a separate decision this file never takes.
\t@outside not remote_ip private_ranges 100.64.0.0/10
\tabort @outside

\treverse_proxy 127.0.0.1:{upstream_port} {{
\t\thealth_uri /healthz
\t\thealth_interval {HEALTH_INTERVAL}
\t\thealth_timeout {HEALTH_TIMEOUT}
\t\thealth_fails {HEALTH_FAILS}
\t\t# The client's own address, not a list the client wrote: the sign-in limits key on it.
\t\theader_up X-Forwarded-For {{remote_host}}
\t\t# Which device certificate the browser showed, replacing any value the client wrote:
\t\t# Haskap refuses one that was revoked even before the gateway restarts.
\t\theader_up {CERT_HEADER} {{http.request.tls.client.fingerprint}}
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


# The header the gateway sets to the SHA-256 (hex) of the browser's device certificate
# (Caddy's {http.request.tls.client.fingerprint}); harness.ui.server accepts a request
# through the gateway only with an active one (harness.access.device_certs.device_allowed).
CERT_HEADER = "X-Haskap-Client-Cert"
# Where the gateway's container sees the gateway folder (docker_command mounts it there), and
# the trust files Haskap writes in it: the device authority's certificate and the pinned list.
CONTAINER_DIR = "/etc/caddy"
CLIENT_CA_FILE = "client-ca.pem"
DEVICES_FILE = "devices.pem"
# The gateway's container name (docker_command).
CONTAINER = "haskap-gateway"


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
def deployed(origin: str, upstream_port: int, extra: list[str] | tuple[str, ...] = ()) -> dict:
    path = gateway_dir() / "Caddyfile"
    want = caddyfile(origin, upstream_port, extra)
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


# Writes the gateway's trust files in gateway_dir(): the device authority's certificate
# (CLIENT_CA_FILE) and the pinned device certificates (DEVICES_FILE, harness.access.device_certs
# .pinned_pems). Both hold certificates only, never a key.
# Returns: The folder.
# Errors: OSError through mkdir, mkstemp, write or replace (the temporary file is removed).
# Side effects: Makes the device authority on first use; creates the folder; writes each file
#   atomically, 0644 so the gateway's container can read it.
def write_trust_files() -> Path:
    from harness.access import device_certs

    folder = gateway_dir()
    folder.mkdir(parents=True, exist_ok=True)
    _write_public(folder / CLIENT_CA_FILE, device_certs.ca_pem().decode())
    _write_public(folder / DEVICES_FILE, "".join(device_certs.pinned_pems()))
    return folder


# Writes text to path atomically (temporary file in the same folder, then os.replace), 0644.
def _write_public(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:   # LF on Windows too
            fh.write(text)
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Saves caddyfile(origin, upstream_port) as the gateway's Caddyfile unless the file there
# was customised (deployed): a customised file is never replaced. The trust files
# (write_trust_files) are written first in every case but the first.
# Returns: {"ok", "state", "path", "detail"}; state as deployed before saving; ok False for a
#   customised file, with the words that say how to update it by hand. With no device
#   certificate yet, the pinned list holds only Haskap's own check certificate, so no browser
#   passes until one is made.
# Errors: ValueError through normalise_origin; OSError through mkdir, mkstemp, write or
#   replace (the temporary file is removed).
# Side effects: Creates the folder if missing; writes the file atomically (0644, so the
#   gateway's container can read it).
def save_caddyfile(origin: str, upstream_port: int, extra: list[str] | tuple[str, ...] = ()) -> dict:
    found = deployed(origin, upstream_port, extra)
    path = Path(found["path"])
    write_trust_files()
    ensure_server_cert([origin, *extra])
    restart = tr("Restart the gateway to use it: {command}", command=f"docker restart {CONTAINER}")
    if found["state"] == "customised":
        return {"ok": False, **found,
                "detail": tr("{path} was changed after Haskap wrote it (or Haskap did not write "
                             "it), so Haskap left it as it is. To update it, copy the changes you "
                             "want from the configuration shown here into that file, or move "
                             "that file away and save again. {restart}.", path=path,
                             restart=restart)}
    if found["state"] == "current":
        return {"ok": True, **found, "detail": tr("{path} is already this configuration.", path=path)}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:   # LF on Windows too
            fh.write(caddyfile(origin, upstream_port, extra))
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    if found["state"] == "absent":
        return {"ok": True, **found, "detail": tr("Saved as {path}.", path=path)}
    return {"ok": True, **found, "detail": tr("Updated {path}. {restart}.", path=path,
                                                     restart=restart)}


# Restarts the gateway's container so it reads its trust files again. The generated
# configuration turns Caddy's admin API off, so `caddy reload` (which goes through that API)
# is not available; a restart rereads everything and takes about a second, and open pages
# reconnect.
# Returns: {"reloaded", "state", "detail"}; state "restarted", "not_running" (no container, or
#   a stopped one: it reads the files when it starts), "no_docker" or "failed" (with docker's
#   words).
# Side effects: Runs `docker inspect` and, for a running container, `docker restart`.
def reload_gateway(timeout: float = 60.0) -> dict:
    from harness.runtime.run_env import subprocess_env

    docker = shutil.which("docker")
    if not docker:
        return {"reloaded": False, "state": "no_docker",
                "detail": tr("Docker is not on this computer. If you run the gateway yourself, "
                             "restart it so it uses the new list of device certificates.")}
    env = subprocess_env()
    try:
        got = subprocess.run([docker, "inspect", "-f", "{{.State.Running}}", CONTAINER],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, env=env, check=False)
        if got.returncode != 0 or got.stdout.strip() != "true":
            return {"reloaded": False, "state": "not_running",
                    "detail": tr("The gateway is not running. It uses the new list of device "
                                 "certificates when it starts.")}
        done = subprocess.run([docker, "restart", "-t", "5", CONTAINER], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"reloaded": False, "state": "failed",
                "detail": tr("The gateway could not be restarted ({why}). Run {command}.",
                             why=exc, command=f"docker restart {CONTAINER}")}
    if done.returncode != 0:
        why = (done.stderr or done.stdout).strip()[:300]
        return {"reloaded": False, "state": "failed",
                "detail": tr("The gateway could not be restarted ({why}). Run {command}.",
                             why=why, command=f"docker restart {CONTAINER}")}
    return {"reloaded": True, "state": "restarted",
            "detail": tr("The gateway was restarted and uses the new list of device certificates.")}


# After a device certificate was made or revoked: writes the trust files again, when the
# gateway is in use (remote access on, or its folder exists), and restarts the gateway.
# Haskap itself refuses a revoked certificate at once either way (harness.ui.server, through
# CERT_HEADER).
# Returns: reload_gateway()'s answer, or state "unused" when the gateway is not in use.
# Errors: OSError through write_trust_files.
def apply_device_change() -> dict:
    if not (load().enabled or gateway_dir().exists()):
        return {"reloaded": False, "state": "unused", "detail": ""}
    write_trust_files()
    return reload_gateway()


# Returns: whether every file the gateway reads is in gateway_dir().
def _complete() -> bool:
    return all((gateway_dir() / f).is_file() for f in (
        "Caddyfile", CLIENT_CA_FILE, DEVICES_FILE, SERVER_CERT_FILE, SERVER_KEY_FILE))


# Keeps the gateway in order while browser access is on: makes its certificate again when it nears
# its end (ensure_server_cert), writes its files for upstream_port again when any is missing (a
# gateway without its Caddyfile starts over and over, and answers nobody), and restarts it to use
# them. A gateway the person stopped or that is not there is left so. Never raises.
# Returns: True when the gateway was restarted.
def upkeep(upstream_port: int = 8765) -> bool:
    try:
        r = load()
        if not r.enabled or gateway_state() not in ("running", "failing"):
            return False
        whole = _complete()
        if not whole:
            save_caddyfile(r.origin, upstream_port, r.extra)
        if ensure_server_cert(r.origins) or not whole:
            reload_gateway()
            return True
    except Exception:  # noqa: BLE001 - upkeep tries again later; the page shows the gateway's state
        return False
    return False


# Closes it while it is not offered (close), else runs upkeep now and then every interval seconds,
# on a daemon thread.
def start_upkeep(upstream_port: int = 8765, interval: float = 12 * 3600) -> None:
    import threading

    def loop():
        if not offered():
            close()
            return
        while True:
            upkeep(upstream_port)
            time.sleep(interval)
    threading.Thread(target=loop, name="gateway-upkeep", daemon=True).start()


# Returns the docker run arguments that start Caddy with conf_dir as its read-only
# configuration, on the host network, restarted with Docker until stopped (so it comes back
# after a reboot). Its certificate authority lives in the haskap_caddy_data volume, so a
# device that trusts it keeps trusting it when the container is made again.
def docker_args(conf_dir: str, data: str = "haskap_caddy_data") -> list[str]:
    return ["docker", "run", "-d", "--name", CONTAINER, "--restart", "unless-stopped",
            "--network", "host", "-v", f"{conf_dir}:/etc/caddy:ro", "-v", f"{data}:/data",
            "-v", "haskap_caddy_config:/config", "caddy:2"]


# Returns docker_args(conf_dir) as one command line, for the documentation and the page.
def docker_command(conf_dir: str) -> str:
    import shlex

    return " ".join(shlex.quote(a) for a in docker_args(conf_dir))


# Returns: The gateway's data volume for the authority certificate pem: haskap_caddy_data_ and the
#   start of its SHA-256. Caddy keeps the certificates it signed (and its intermediate) there and
#   reuses them, so a new authority gets a volume of its own and never serves one signed by the
#   last.
def data_volume(pem: bytes) -> str:
    import hashlib

    return "haskap_caddy_data_" + hashlib.sha256(pem).hexdigest()[:12]


# Haskap's gateway authority: its certificate in gateway_dir() (the one another device trusts for
# the gateway's HTTPS, put in every device's file) and its key in Haskap's settings folder (0600,
# never in the folder the gateway reads), with which Haskap signs the gateway's certificate.
ROOT_FILE = "gateway-ca.crt"
ROOT_KEY_FILE = "gateway-ca.key"
# The gateway's own HTTPS certificate and key in gateway_dir() (ensure_server_cert), for every
# address it answers for; 397 days, made again well before it ends.
SERVER_CERT_FILE = "server.crt"
SERVER_KEY_FILE = "server.key"
SERVER_DAYS = 397
SERVER_RENEW_DAYS = 60
# What the authority may vouch for (its name constraints, RFC 5280 4.2.1.10): private, shared and
# link-local network addresses, and names under the suffixes local networks use. A public name or
# address is outside them, so a stolen key still cannot pass for a public site.
PERMITTED_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                  "169.254.0.0/16", "fc00::/7", "fe80::/10")
PERMITTED_SUFFIXES = ("local", "lan", "home.arpa", "internal", "home", "localdomain")
ROOT_DAYS = 3650


# Returns: whether host is inside the name constraints nets (IP networks) and names (DNS suffixes).
def _covered(host: str, nets: list, names: list) -> bool:
    try:
        ip = ipaddress.ip_address(host)
        return any(ip in n for n in nets if n.version == ip.version)
    except ValueError:
        return any(host == n or host.endswith("." + n) for n in names)


# Returns: whether the authority certificate at crt is the one of the key at key.
def _signed_by(crt: Path, key: Path) -> bool:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    try:
        return x509.load_pem_x509_certificate(crt.read_bytes()).public_key() == \
            serialization.load_pem_private_key(key.read_bytes(), None).public_key()
    except (OSError, ValueError):
        return False


# Makes Haskap's gateway authority in folder when it is missing, or when origin's host is outside
# its name constraints (an address that is not private, or a name under none of the local
# suffixes: that host is then added to them, and devices need new files).
# Its certificate is also kept beside its key, in the settings folder: a gateway folder that went
# missing gets the same authority back, and every device's file goes on working.
# Returns: The authority's certificate (PEM bytes).
# Side effects: Writes ROOT_FILE (0644) in folder and beside the key, and ROOT_KEY_FILE (0600).
def ensure_gateway_ca(origin: str | list[str] | tuple[str, ...], folder: Path | None = None) -> bytes:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder = folder or gateway_dir()
    wanted = [origin] if isinstance(origin, str) else list(origin)
    hosts = [urlsplit(normalise_origin(o)).hostname or "" for o in wanted]
    crt, key_path = folder / ROOT_FILE, ca_key_path()
    kept = key_path.with_name(ROOT_FILE)
    try:
        if not crt.exists() and _signed_by(kept, key_path):
            folder.mkdir(parents=True, exist_ok=True)
            _write_public(crt, kept.read_text(encoding="utf-8"))
        have = x509.load_pem_x509_certificate(crt.read_bytes())
        nc = have.extensions.get_extension_for_class(x509.NameConstraints).value
        nets = [g.value for g in nc.permitted_subtrees or [] if isinstance(g, x509.IPAddress)]
        names = [g.value for g in nc.permitted_subtrees or [] if isinstance(g, x509.DNSName)]
        if key_path.is_file() and all(_covered(h, nets, names) for h in hosts):
            if not kept.exists():
                _write_public(kept, crt.read_text(encoding="utf-8"))
            return crt.read_bytes()
    except (OSError, ValueError, x509.ExtensionNotFound):
        pass
    nets = [ipaddress.ip_network(n) for n in PERMITTED_NETS]
    names = list(PERMITTED_SUFFIXES)
    for host in hosts:
        if _covered(host, nets, names):
            continue
        try:
            ip = ipaddress.ip_address(host)
            nets.append(ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}"))
        except ValueError:
            names.append(host)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap gateway"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Haskap")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=ROOT_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=True, crl_sign=True,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.NameConstraints(
                permitted_subtrees=[x509.IPAddress(n) for n in nets] + [x509.DNSName(n) for n in names],
                excluded_subtrees=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    folder.mkdir(parents=True, exist_ok=True)
    _write_private(key_path, key)
    out = cert.public_bytes(serialization.Encoding.PEM)
    _write_public(kept, out.decode())
    _write_public(crt, out.decode())
    return out


# Returns: the gateway authority's key path: gateway-ca.key in Haskap's settings folder.
def ca_key_path() -> Path:
    return config_dir() / ROOT_KEY_FILE


# Writes key to path as PEM, atomically, 0600 (its folder made 0700 when it is the settings one).
def _write_private(path: Path, key) -> None:
    from cryptography.hazmat.primitives import serialization

    path.parent.mkdir(parents=True, exist_ok=True)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem)
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Makes the gateway's HTTPS certificate and key in folder for every host of origins, signed by the
# gateway authority (ensure_gateway_ca), unless the one there already names exactly those hosts,
# was signed by the authority as it is now and has more than SERVER_RENEW_DAYS left.
# Returns: True when it was made (the gateway must then restart to use it).
# Side effects: Writes SERVER_CERT_FILE (0644) and SERVER_KEY_FILE (0600; the gateway's container
#   reads it as root) in folder.
def ensure_server_cert(origins: list[str] | tuple[str, ...], folder: Path | None = None,
                       now: float | None = None) -> bool:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID

    folder = folder or gateway_dir()
    ca_pem = ensure_gateway_ca(list(origins), folder)
    ca = x509.load_pem_x509_certificate(ca_pem)
    hosts = list(dict.fromkeys(urlsplit(normalise_origin(o)).hostname or "" for o in origins))
    sans = []
    for h in hosts:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            sans.append(x509.DNSName(h))
    when = datetime.datetime.fromtimestamp(time.time() if now is None else now, datetime.UTC)
    try:
        have = x509.load_pem_x509_certificate((folder / SERVER_CERT_FILE).read_bytes())
        names = have.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (set(names) == set(sans) and have.issuer == ca.subject
                and have.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
                == x509.SubjectKeyIdentifier.from_public_key(ca.public_key()).digest
                and have.not_valid_after_utc - when > datetime.timedelta(days=SERVER_RENEW_DAYS)
                and (folder / SERVER_KEY_FILE).is_file()):
            return False
    except (OSError, ValueError, x509.ExtensionNotFound):
        pass
    ca_key = serialization.load_pem_private_key(ca_key_path().read_bytes(), None)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            # An empty subject: its names are only in subjectAltName (critical then, RFC 5280
            # 4.2.1.6), so no verifier reads an address as a host name against the authority's
            # name constraints (OpenSSL checks a host-like common name that way).
            .subject_name(x509.Name([]))
            .issuer_name(ca.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(when - datetime.timedelta(minutes=5))
            .not_valid_after(when + datetime.timedelta(days=SERVER_DAYS))
            .add_extension(x509.SubjectAlternativeName(sans), critical=True)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=False, crl_sign=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_private(folder / SERVER_KEY_FILE, key)
    _write_public(folder / SERVER_CERT_FILE, cert.public_bytes(serialization.Encoding.PEM).decode())
    return True


# Runs docker with args; never raises.
# Returns: (returncode, the first 300 characters of what it said); 127 when docker is missing,
#   124 on a timeout.
def _docker(args: list[str], timeout: float) -> tuple[int, str]:
    from harness.runtime.run_env import subprocess_env

    docker = shutil.which("docker")
    if not docker:
        return 127, "docker is not installed"
    try:
        done = subprocess.run([docker, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env=subprocess_env(), check=False)
    except subprocess.TimeoutExpired:
        return 124, f"docker {args[0]} took longer than {int(timeout)} seconds"
    except OSError as exc:
        return 126, str(exc)
    return done.returncode, (done.stderr or done.stdout).strip()[:300]


# Returns the gateway container's state: "running", "failing" (it ends as soon as it starts, and
#   Docker starts it again and again: Docker calls that running too), "stopped", "absent" or
#   "no_docker".
def gateway_state() -> str:
    if not shutil.which("docker"):
        return "no_docker"
    code, said = _docker(["inspect", "-f", "{{.State.Running}} {{.State.Restarting}}", CONTAINER], 20)
    if code != 0:
        return "absent"
    running, _, again = said.partition(" ")
    return "stopped" if running != "true" else "failing" if again == "true" else "running"


# Returns the gateway authority's certificate (ROOT_FILE): {"pem", "sha256"} (the
#   SHA-256 fingerprint as openssl prints it, AA:BB:...), or None when there is no copy.
def root_cert() -> dict | None:
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    try:
        pem = (gateway_dir() / ROOT_FILE).read_bytes()
        der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    except (OSError, ValueError):
        return None
    digest = hashlib.sha256(der).hexdigest().upper()
    return {"pem": pem.decode("ascii", "replace"),
            "sha256": ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))}


# Returns "ufw" when this computer's ufw firewall is on (it blocks the gateway's port for
# other devices until allowed; Haskap cannot tell from here whether it is), else "".
def firewall() -> str:
    try:
        text = Path("/etc/ufw/ufw.conf").read_text(encoding="utf-8")
    except OSError:
        return ""
    return "ufw" if re.search(r"(?m)^\s*ENABLED\s*=\s*yes\b", text) else ""


# Sets up and starts the gateway for origin in one go: saves its file and trust files
# (save_caddyfile; a file the person edited is kept and used), starts its container (made with
# docker_args when there is none, started when stopped, restarted when running so it reads the
# files again), and checks it answers with Haskap behind it (check_gateway, verified with the
# gateway authority's certificate, ROOT_FILE, which save_caddyfile makes with ensure_gateway_ca).
# Returns: {"ok", "state", "detail"}; state "running" (ok), "no_docker", "failed" (docker's words) or "no_answer" (the check's words). With a
#   customised file "kept" is True.
# Side effects: Writes in gateway_dir(); runs docker (run may pull caddy:2 first); one HTTPS
#   request per check, for up to wait seconds.
def start_gateway(origin: str, upstream_port: int, wait: float = 90.0,
                  extra: list[str] | tuple[str, ...] = ()) -> dict:
    saved = save_caddyfile(origin, upstream_port, extra)
    kept = saved.get("state") == "customised"
    state = gateway_state()
    if state == "no_docker":
        return {"ok": False, "state": "no_docker",
                "detail": tr("Docker is not on this computer. Install Docker, then press Turn on again.")}
    data = data_volume((gateway_dir() / ROOT_FILE).read_bytes())
    if state != "absent":
        # A container made for another authority (or before there was one) is made again.
        _, mounts = _docker(["inspect", "-f", "{{range .Mounts}}{{.Name}} {{end}}", CONTAINER], 20)
        if data not in mounts.split():
            _docker(["rm", "-f", CONTAINER], 60)
            for old in mounts.split():
                if old.startswith("haskap_caddy_data"):
                    _docker(["volume", "rm", old], 60)
            state = "absent"
    if state == "absent":
        code, said = _docker(docker_args(str(gateway_dir()), data)[1:], 600)
    elif state == "stopped":
        code, said = _docker(["start", CONTAINER], 60)
    else:
        code, said = _docker(["restart", "-t", "5", CONTAINER], 60)
    if code != 0:
        return {"ok": False, "state": "failed", "kept": kept,
                "detail": tr("The gateway did not start ({why}).", why=said)}
    root = gateway_dir() / ROOT_FILE
    deadline = time.monotonic() + wait
    last = {"detail": tr("The gateway did not answer.")}
    while True:
        last = check_gateway(origin, str(root), timeout=5)
        if last.get("ok"):
            return {"ok": True, "state": "running", "kept": kept,
                    "detail": tr("The gateway is running for {origin}.",
                                 origin=normalise_origin(origin))}
        if time.monotonic() >= deadline:
            return {"ok": False, "state": "no_answer", "kept": kept, "detail": last["detail"]}
        time.sleep(0.5)


# Stops the gateway's container, if there is one; it stays stopped after a reboot.
# Returns: {"ok", "detail"}.
def stop_gateway() -> dict:
    if gateway_state() not in ("running", "failing"):
        return {"ok": True, "detail": ""}
    code, said = _docker(["stop", "-t", "5", CONTAINER], 60)
    return {"ok": code == 0, "detail": "" if code == 0 else f"The gateway did not stop ({said})."}


# While it is not offered: turns off what was turned on before (an earlier version, or a test) and
# stops its gateway, so nothing of it stays open or restarts with Docker. The certificates and the
# gateway's files stay. Only a gateway that reads this Haskap's own folder (gateway_dir) is stopped:
# another Haskap's on this computer has the same name. Tried again at the next start when Docker
# could not stop it. Never raises.
# Returns: True when it was on and is now off, with its gateway stopped.
def close() -> bool:
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
        if offered() or not isinstance(raw, dict) or raw.get("enabled") is not True:
            return False
        code, said = _docker(["inspect", "-f", '{{range .Mounts}}{{if eq .Destination "' + CONTAINER_DIR
                              + '"}}{{.Source}}{{end}}{{end}}', CONTAINER], 20)
        if code == 0:
            if said == str(gateway_dir()) and _docker(["stop", "-t", "5", CONTAINER], 60)[0] != 0:
                return False
        elif code != 127 and "no such" not in said.lower():
            return False    # Docker did not answer: it may start the gateway again later
        _write({"enabled": False, "origin": str(raw.get("origin") or ""), "anywhere": raw.get("anywhere") is True})
        return True
    except (OSError, ValueError):
        return False


# Private networks (VPNs) this computer is on that other devices of the person's can also join
# from anywhere, by the interface name each one's software gives it.
# (Headscale's devices use Tailscale's own client, so they show as Tailscale.)
_VPN_KINDS = (("tailscale", "Tailscale"), ("wt", "NetBird"), ("zt", "ZeroTier"),
              ("wg", "WireGuard"), ("nebula", "Nebula"))


# Returns: this computer's address on each VPN it is connected to: [{"name", "interface",
#   "address"}] for every interface named like one of _VPN_KINDS that is up and has an IPv4
#   address in 10/8, 172.16/12, 192.168/16 or 100.64/10; [] when `ip` is missing or says nothing usable.
# Side effects: Runs `ip -j -4 addr show` (reads only).
def vpns() -> list[dict]:
    from harness.runtime.run_env import subprocess_env

    ip = shutil.which("ip")
    if not ip:
        return []
    try:
        done = subprocess.run([ip, "-j", "-4", "addr", "show"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=10, env=subprocess_env(), check=False)
        links = json.loads(done.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    # The addresses the gateway accepts devices from (its @outside matcher).
    inside = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                 "100.64.0.0/10")]
    out = []
    for link in links if isinstance(links, list) else []:
        name = str(link.get("ifname") or "")
        kind = next((k for prefix, k in _VPN_KINDS if name.startswith(prefix)), "")
        if not kind or "UP" not in (link.get("flags") or []):
            continue
        for a in link.get("addr_info") or []:
            try:
                addr = ipaddress.ip_address(str(a.get("local") or ""))
            except ValueError:
                continue
            if addr.version == 4 and any(addr in n for n in inside):
                out.append({"name": kind, "interface": name, "address": str(addr)})
    return out


# Returns: the extra addresses for from anywhere: https on port at this computer's address on
#   each VPN it is connected to (vpns).
def anywhere_origins(port: int) -> list[str]:
    return [f"https://{v['address']}:{port}" for v in vpns()]


# Returns the address to offer first for another device: this computer's private IP address
# (a phone finds it on any network; not every phone resolves <name>.local), else the first
# suggestion, else "".
def best_origin(port: int = 8443) -> str:
    found = suggestions(port)
    for o in found:
        try:
            ipaddress.ip_address(urlsplit(o).hostname or "")
            return o
        except ValueError:
            continue
    return found[0] if found else ""


# Returns: the address origin should move to when it is an IP address this computer no longer
#   has (a new network, or a new address from the router) and it has another, else "".
def moved(origin: str) -> str:
    try:
        u = urlsplit(normalise_origin(origin))
        ipaddress.ip_address(u.hostname or "")
    except ValueError:
        return ""
    now = best_origin(u.port or 443)
    if not now or urlsplit(now).hostname == u.hostname:
        return ""
    try:
        ipaddress.ip_address(urlsplit(now).hostname or "")
    except ValueError:
        return ""
    return now


# Checks from the execution computer, through the gateway, that it answers for origin and
# that Haskap answers behind it (GET <origin>/healthz).
# Inputs: ca_file is Caddy's root certificate; without it the certificate and host name
#   are not verified, and the result says so. The request shows Haskap's own check
#   certificate (harness.access.device_certs.check_identity), which the gateway's pinned list
#   always holds.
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
                "detail": tr("The certificate file {path} could not be read ({why}).",
                             path=ca_file, why=exc)}
    if not ca_file:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        from harness.access import device_certs

        crt, key = device_certs.check_identity()
        ctx.load_cert_chain(str(crt), str(key))
    except (OSError, ValueError, ssl.SSLError) as exc:
        return {"ok": False, "verified": False,
                "detail": tr("Haskap's check certificate could not be used ({why}).", why=exc)}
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
                "detail": (tr("The gateway answered for {origin} and Haskap is running behind "
                              "it.", origin=o) if ok
                           else tr("The gateway answered, but not with Haskap."))
                          + ("" if verified else " " + tr(
                              "The certificate was not verified from the execution computer."))}
    except urllib.error.HTTPError as exc:
        if exc.code in (502, 503, 504):
            return {"ok": False, "verified": verified,
                    "detail": tr("The gateway is running for {origin}, but Haskap did not answer it "
                                 "(HTTP {code}).", origin=o, code=exc.code)}
        return {"ok": False, "verified": verified, "detail": tr("The gateway answered HTTP {code}.",
                                                                     code=exc.code)}
    except ssl.SSLError as exc:
        return {"ok": False, "verified": verified, "detail": _tls_failure(exc)}
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError):
            return {"ok": False, "verified": verified, "detail": _tls_failure(reason)}
        if isinstance(reason, (ConnectionResetError, BrokenPipeError)):
            # Something answered and cut the connection: what a refusal of the check certificate
            # is when the request was already on its way (TLS 1.3 sends it at once).
            return {"ok": False, "verified": verified, "detail": _refused_check(reason)}
        return {"ok": False, "verified": verified,
                "detail": tr("Nothing answered at {address} ({why}). Start the gateway, or "
                             "check the address.", address=f"{u.hostname}:{u.port or 443}",
                             why=reason)}


# Returns: That the gateway refused Haskap's check certificate, and ``why`` as it was seen here.
def _refused_check(why) -> str:
    return tr("The gateway refused Haskap's check certificate ({why}). It may be running "
              "with older trust files: save its file again and run {command}.", why=why,
              command=f"docker restart {CONTAINER}")


# Returns: What a TLS failure says: the gateway refused Haskap's check certificate (it runs
#   with older trust files: restart it; seen as its alert, or as the connection's end when that
#   came first), or the gateway's own certificate was not accepted.
def _tls_failure(exc: ssl.SSLError) -> str:
    why = str(exc.reason or exc)
    if isinstance(exc, ssl.SSLEOFError) or any(
            w in why.upper() for w in ("CERTIFICATE_REQUIRED", "BAD_CERTIFICATE",
                                       "UNKNOWN_CA", "CERTIFICATE_UNKNOWN")):
        return _refused_check(why)
    return tr("The gateway's certificate was not accepted ({why}).", why=why)
