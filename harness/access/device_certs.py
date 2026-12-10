# harness/access/device_certs.py
# Purpose: Device certificates for the HTTPS gateway: Haskap's own client certificate authority,
#   one certificate per device (offered as a password-protected .p12 file), the list, and revocation.
# Used by: harness.runtime.remote_access (the gateway's trust files), harness.ui.server (Settings >
#   Access & devices), harness.access.commands (`harness access certs`).
#
# The owner asked that someone who finds the gateway's address cannot even reach the sign-in
# page without a device certificate. So the gateway (Caddy) asks every browser for a client
# certificate during the TLS handshake and accepts only one that this authority signed and that
# is still on the list of device certificates; without one the handshake fails and nothing of
# Haskap answers. The sign-in (email, password, emailed code) still applies on top.
#
# The authority is separate from the gateway's own server authority (Caddy's `tls internal`).
# Its private key is made on first use and kept in Haskap's settings folder (files.config_dir(),
# hidden from every agent by harness.runtime.sandbox), mode 0600; it is never served, logged or
# put in a .p12 file. The authority's certificate is not given to devices either, so no device
# is asked to trust it for anything.
#
# A device's key is made here, packed with its certificate into a PKCS#12 file protected by a
# random one-time password, handed back once and then forgotten: Haskap keeps only the
# certificate (public) and its facts. Revoking takes the certificate off the list at once:
# Haskap refuses requests from the gateway that carry it (device_allowed), and the gateway's
# pinned list (harness.runtime.remote_access.write_trust_files) is written again and the
# gateway restarted.
#
# Each change holds the cross-process lock (files.locked) because the UI server and the
# `harness access` commands both change the list.

from __future__ import annotations

import datetime
import hashlib
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.access import files

log = logging.getLogger("harness.access")

# How long a device certificate lasts. Client certificates are not under the browsers' 398-day
# limit for server certificates; two years means the owner makes one again rarely.
VALID_DAYS = 730
# How long the authority itself lasts.
CA_DAYS = 3650
# The longest device name kept.
NAME_MAX = 60
# The one-time password: letters and digits that are easy to tell apart and to type on a phone
# (no 0/o, 1/l/i), with no dashes. 20 from 31 symbols is about 99 bits: far beyond guessing,
# whichever PKCS#12 encryption the file uses.
PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
PASSWORD_LENGTH = 20
# How often a device's "last seen" is written at most (it is kept in memory in between).
SEEN_EVERY = 300.0


# A refusal with its reason slug ("name", "duplicate", "unknown", "revoked") and an English
# sentence that says what to do.
class DeviceCertError(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# What make() hands back once: the public record, the .p12 file's bytes, its one-time password
# and a file name for it.
@dataclass(frozen=True)
class Made:
    record: dict
    p12: bytes
    password: str
    filename: str


# Returns the authority's private key path (PEM, 0600).
def ca_key_path() -> Path:
    return files.config_dir() / "device-ca.key"


# Returns the authority's certificate path (PEM).
def ca_cert_path() -> Path:
    return files.config_dir() / "device-ca.crt"


# Returns the list's path: {"devices": [record...], "check": the check identity's fingerprint}.
def list_path() -> Path:
    return files.config_dir() / "device-certs.json"


# Returns: The SHA-256 of a certificate's DER bytes as lowercase hex, the form Caddy's
#   {http.request.tls.client.fingerprint} placeholder gives.
def fingerprint(cert) -> str:
    from cryptography.hazmat.primitives import serialization

    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


# Returns: a timezone-aware UTC datetime for the Unix time t.
def _utc(t: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(t, tz=datetime.UTC)


# Returns a certificate builder for subject, signed by issuer, valid from a minute before now
# (a device clock a little behind) for days, with a random serial.
def _builder(subject, issuer, public_key, now: float, days: int):
    from cryptography import x509

    return (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer).public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(_utc(now - 60))
            .not_valid_after(_utc(now + days * 86400)))


# Returns: A device (leaf) certificate for public_key named name, signed by the authority: not
# a CA, digital signature only, for client authentication only.
def _leaf(name: str, public_key, ca_cert, ca_key, now: float):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    subject = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Haskap"),
                         x509.NameAttribute(NameOID.COMMON_NAME, name)])
    ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    return (_builder(subject, ca_cert.subject, public_key, now, VALID_DAYS)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=False, crl_sign=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))


# Returns a new EC P-256 private key. P-256 client certificates work in current browsers on
# iOS, Android, macOS, Windows and Linux, and keep the handshake small.
def _new_key():
    from cryptography.hazmat.primitives.asymmetric import ec

    return ec.generate_private_key(ec.SECP256R1())


# Makes the authority: an EC P-256 key (written 0600) and a self-signed CA certificate that may
# sign device certificates only (path length 0), and the check identity (_make_check).
# Returns: (certificate, key).
# Side effects: Writes the key, the certificate and the list; every device certificate already
#   listed (signed by a lost authority) is recorded as revoked.
def _create_ca(now: float):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import NameOID

    key = _new_key()
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Haskap"),
                      x509.NameAttribute(NameOID.COMMON_NAME,
                                         f"Haskap device certificates {secrets.token_hex(4)}")])
    cert = (_builder(name, name, key.public_key(), now, CA_DAYS)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=True, crl_sign=True,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(key, hashes.SHA256()))
    files.write_bytes(ca_key_path(), key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    files.write_bytes(ca_cert_path(), cert.public_bytes(serialization.Encoding.PEM))
    data = files.read_json(list_path())
    devices = [d for d in data.get("devices") or [] if isinstance(d, dict)]
    for d in devices:
        if not d.get("revoked_at"):
            d["revoked_at"] = now
            d["revoked_why"] = "new authority"
    files.write_json(list_path(), {"devices": devices, "check": _make_check(cert, key, now)})
    log.info("device certificate authority made")
    return cert, key


# Returns the check identity's certificate path (PEM) and key path (PEM, 0600).
def check_paths() -> tuple[Path, Path]:
    return files.config_dir() / "device-check.crt", files.config_dir() / "device-check.key"


# Makes the check identity: a certificate the authority signs for Haskap itself, whose key stays
# in the settings folder beside the authority's own key (so it adds no exposure). "Check the
# gateway" presents it (harness.runtime.remote_access.check_gateway), and it is always on the
# gateway's pinned list, which so is never empty: Caddy's file loader refuses a file without a
# certificate.
# Returns: Its fingerprint.
# Side effects: Writes both files 0600.
def _make_check(ca_cert, ca_key, now: float) -> str:
    from cryptography.hazmat.primitives import serialization

    key = _new_key()
    cert = _leaf("Haskap gateway check", key.public_key(), ca_cert, ca_key, now)
    crt_path, key_path = check_paths()
    files.write_bytes(key_path, key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    files.write_bytes(crt_path, cert.public_bytes(serialization.Encoding.PEM))
    return fingerprint(cert)


# Returns: The check identity's certificate, or None when it is missing, unreadable, not
#   signed by ca_cert's key or expires within a day.
def _read_check(ca_cert, now: float):
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature

    try:
        cert = x509.load_pem_x509_certificate(check_paths()[0].read_bytes())
        if not check_paths()[1].is_file():
            return None
        cert.verify_directly_issued_by(ca_cert)
    except (OSError, ValueError, TypeError, InvalidSignature):
        return None
    if cert.not_valid_after_utc.timestamp() < now + 86400:
        return None
    return cert


# Returns the check identity's (certificate path, key path), made on first use and made again
# when it expires within a day or the authority changed.
# Errors: OSError and RealDataRefused through the writes.
def check_identity(now: float | None = None) -> tuple[Path, Path]:
    now = time.time() if now is None else now
    ca_cert, ca_key = ensure_ca(now)
    with files.locked(list_path()):
        if _read_check(ca_cert, now) is None:
            fp = _make_check(ca_cert, ca_key, now)
            data = files.read_json(list_path())
            files.write_json(list_path(), {**data, "check": fp})
    _forget_cache()
    return check_paths()


# Reads the authority's certificate and key.
# Returns: (certificate, key), or None when either file is missing or unreadable.
def _read_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    try:
        cert = x509.load_pem_x509_certificate(ca_cert_path().read_bytes())
        key = serialization.load_pem_private_key(ca_key_path().read_bytes(), password=None)
    except (OSError, ValueError):
        return None
    return cert, key


# Returns the authority (certificate, key), made on first use (_create_ca).
# Errors: OSError and harness.paths.RealDataRefused through the writes.
def ensure_ca(now: float | None = None):
    now = time.time() if now is None else now
    with files.locked(list_path()):
        found = _read_ca()
        return found if found is not None else _create_ca(now)


# Returns: The authority's certificate as PEM bytes (made on first use).
def ca_pem() -> bytes:
    from cryptography.hazmat.primitives import serialization

    return ensure_ca()[0].public_bytes(serialization.Encoding.PEM)


# Tells whether the authority exists (both its files read), without making it.
def ca_exists() -> bool:
    return _read_ca() is not None


# Returns: name with outer spaces removed and inner runs of white space made one space.
# Errors: DeviceCertError("name") for an empty name, one longer than NAME_MAX, or one with a
#   control character.
def clean_name(name: object) -> str:
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    if not text:
        raise DeviceCertError("name", "Give the device a name, for example “Alex’s phone”.")
    if len(text) > NAME_MAX:
        raise DeviceCertError("name", f"Use a name of at most {NAME_MAX} characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise DeviceCertError("name", "The name cannot contain control characters.")
    return text


# Returns: A new one-time password: PASSWORD_LENGTH letters and digits of PASSWORD_ALPHABET, with
#   no dashes or spaces (a dash shown between groups reads as spacing, not part of the password).
def new_password() -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(PASSWORD_LENGTH))


# Returns: The PKCS#12 encryption for password. Current devices (iOS 18 and later, macOS 15 and
#   later, Android, Windows 10 and 11, Firefox and Chrome on Linux) open PBES2: AES-256-CBC with
#   a PBKDF2-HMAC-SHA256 key and an HMAC-SHA256 integrity check, the current OpenSSL default.
#   Apple's Security framework before iOS 18 and macOS 15 opens only the legacy form
#   (3-key TripleDES, SHA-1 MAC), offered for those devices with legacy=True; with a random
#   ~99-bit password its weaker key derivation still cannot be guessed.
#   https://cryptography.io/en/latest/hazmat/primitives/asymmetric/serialization/#cryptography.hazmat.primitives.serialization.PrivateFormat.encryption_builder
def _p12_encryption(password: str, *, legacy: bool):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import PrivateFormat, pkcs12

    b = PrivateFormat.PKCS12.encryption_builder()
    if legacy:
        b = (b.kdf_rounds(2048).key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
             .hmac_hash(hashes.SHA1()))
    else:
        b = (b.kdf_rounds(20000).key_cert_algorithm(pkcs12.PBES.PBESv2SHA256AndAES256CBC)
             .hmac_hash(hashes.SHA256()))
    return b.build(password.encode())


# Returns: The list's device records, as stored (records that are not objects dropped).
def _records() -> list[dict]:
    return [d for d in files.read_json(list_path()).get("devices") or [] if isinstance(d, dict)]


# Returns: A record's state at now: "revoked", "expired" or "active".
def _state(rec: dict, now: float) -> str:
    if rec.get("revoked_at"):
        return "revoked"
    expires = rec.get("expires")
    if not isinstance(expires, int | float) or expires <= now:
        return "expired"
    return "active"


# Returns: rec's public fields for the page and the CLI: id, name, made, expires, last_seen,
#   revoked_at, state, legacy and a short fingerprint.
def _public(rec: dict, now: float) -> dict:
    seen = max(float(rec.get("last_seen") or 0), _SEEN.get(str(rec.get("fingerprint")), 0.0))
    return {"id": str(rec.get("id") or ""), "name": str(rec.get("name") or ""),
            "made": rec.get("made") or 0, "expires": rec.get("expires") or 0,
            "last_seen": seen, "revoked_at": rec.get("revoked_at") or 0,
            "state": _state(rec, now), "legacy": bool(rec.get("legacy")),
            "fingerprint": str(rec.get("fingerprint") or "")[:16]}


# Makes a certificate for the device named name, with the authority (made on first use).
# Inputs: legacy chooses the older PKCS#12 encryption (see _p12_encryption); trust, the
#   gateway's root certificate (PEM), is put in the .p12 file beside the device's own, so one
#   file gives the device both (a device that imports CA certificates from it then trusts the
#   gateway's HTTPS too).
# Returns: Made: the record, the .p12 bytes, the one-time password and a file name. Neither the
#   device's key nor the password is kept anywhere.
# Errors: DeviceCertError("name") through clean_name; DeviceCertError("duplicate") when an
#   active device certificate already has that name; OSError and RealDataRefused through writes.
# Side effects: Adds the record to the list (0600) and logs that a certificate was made (with
#   its id, never the password or the key).
def make(name: object, *, legacy: bool = False, now: float | None = None,
         trust: bytes | None = None) -> Made:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    label = clean_name(name)
    now = time.time() if now is None else now
    ca_cert, ca_key = ensure_ca(now)
    with files.locked(list_path()):
        data = files.read_json(list_path())
        devices = [d for d in data.get("devices") or [] if isinstance(d, dict)]
        if any(d.get("name") == label and _state(d, now) == "active" for d in devices):
            raise DeviceCertError("duplicate", f"A device certificate named “{label}” already "
                                               "exists. Revoke it first, or choose another name.")
        key = _new_key()
        cert = _leaf(label, key.public_key(), ca_cert, ca_key, now)
        password = new_password()
        cas = [x509.load_pem_x509_certificate(trust)] if trust else None
        p12 = pkcs12.serialize_key_and_certificates(
            f"Haskap: {label}".encode(), key, cert, cas,
            _p12_encryption(password, legacy=legacy))
        fp = fingerprint(cert)
        rec = {"id": fp[:12], "name": label, "fingerprint": fp,
               "serial": format(cert.serial_number, "x"), "made": now,
               "expires": now + VALID_DAYS * 86400, "revoked_at": 0, "last_seen": 0,
               "legacy": legacy,
               "pem": cert.public_bytes(serialization.Encoding.PEM).decode()}
        devices.append(rec)
        files.write_json(list_path(), {**data, "devices": devices})
    _forget_cache()
    log.info("device certificate %s made", rec["id"])
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-.") or "device"
    return Made(record=_public(rec, now), p12=p12, password=password,
                filename=f"haskap-{safe[:40]}.p12")


# Returns: An Apple configuration profile (.mobileconfig, XML, unsigned) for an iPhone or iPad
#   that installs both at once: the gateway's root certificate (trust, PEM; a root payload, which
#   the person then turns on under Settings > General > About > Certificate Trust Settings) and
#   made's .p12 file (a PKCS#12 payload; iOS asks for its password while installing, since the
#   profile does not hold it).
#   https://developer.apple.com/documentation/devicemanagement/certificateroot
#   https://developer.apple.com/documentation/devicemanagement/certificatepkcs12
def apple_profile(made: Made, trust: bytes) -> bytes:
    import plistlib
    import uuid

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    root = x509.load_pem_x509_certificate(trust).public_bytes(serialization.Encoding.DER)
    rid = made.record["id"]
    def payload(kind: str, part: str, name: str, content: bytes, **more) -> dict:
        return {"PayloadType": kind, "PayloadVersion": 1, "PayloadIdentifier": f"haskap.{rid}.{part}",
                "PayloadUUID": str(uuid.uuid4()).upper(), "PayloadDisplayName": name,
                "PayloadContent": content, **more}
    profile = {"PayloadType": "Configuration", "PayloadVersion": 1,
               "PayloadIdentifier": f"haskap.{rid}", "PayloadUUID": str(uuid.uuid4()).upper(),
               "PayloadDisplayName": f"Haskap: {made.record['name']}",
               "PayloadDescription": "Opens Haskap through its gateway: the gateway's certificate "
                                     "and this device's own.",
               "PayloadContent": [
                   payload("com.apple.security.root", "gateway", "Haskap gateway", root),
                   payload("com.apple.security.pkcs12", "device", made.record["name"], made.p12,
                           PayloadCertificateFileName=made.filename)]}
    return plistlib.dumps(profile, fmt=plistlib.FMT_XML)


# Returns: Every device certificate's public fields (_public), newest first.
def listing(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return sorted((_public(r, now) for r in _records()), key=lambda r: r["made"], reverse=True)


# Tells whether at least one device certificate is active (not revoked, not expired).
def any_active(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return any(_state(r, now) == "active" for r in _records())


# Revokes the device certificate with id cert_id (or its full fingerprint).
# Returns: Its public fields after revoking.
# Errors: DeviceCertError("unknown") when no certificate has that id; ("revoked") when it was
#   already revoked.
# Side effects: Records revoked_at in the list and logs it; Haskap refuses it on the next
#   request (device_allowed rereads a changed list). Writing the gateway's pinned list and
#   reloading the gateway is the caller's (harness.runtime.remote_access.apply_device_change).
def revoke(cert_id: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    want = str(cert_id or "").strip().lower()
    with files.locked(list_path()):
        data = files.read_json(list_path())
        devices = [d for d in data.get("devices") or [] if isinstance(d, dict)]
        rec = next((d for d in devices if want and want in (d.get("id"), d.get("fingerprint"))),
                   None)
        if rec is None:
            raise DeviceCertError("unknown", f"No device certificate has the id {cert_id}.")
        if rec.get("revoked_at"):
            raise DeviceCertError("revoked", f"The certificate for {rec.get('name')} was "
                                             "already revoked.")
        rec["revoked_at"] = now
        files.write_json(list_path(), {**data, "devices": devices})
    _forget_cache()
    log.info("device certificate %s revoked", rec.get("id"))
    return _public(rec, now)


# Returns: The PEM certificates the gateway pins: the check identity first (check_identity, made
#   when missing), then every active device certificate.
def pinned_pems(now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    crt, _key = check_identity(now)
    out = [crt.read_text(encoding="utf-8")]
    out += [str(r.get("pem")) for r in _records() if _state(r, now) == "active" and r.get("pem")]
    return out


# ---- What the UI server asks on each request through the gateway --------------------------

# The active fingerprints, cached against the list file's (path, inode, size, mtime).
_CACHE: dict = {"stat": None, "active": frozenset()}
_LOCK = threading.Lock()
# Last seen per fingerprint, in memory; written to the list at most every SEEN_EVERY.
_SEEN: dict[str, float] = {}
_SEEN_WRITTEN: dict[str, float] = {}


# Drops the cached active fingerprints (after this process changed the list).
def _forget_cache() -> None:
    with _LOCK:
        _CACHE["stat"] = None


# Returns: The fingerprints of the active device certificates, reread when the list changed.
def _active(now: float) -> frozenset:
    path = list_path()
    try:
        st = path.stat()
        key = (str(path), st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return frozenset()
    with _LOCK:
        if _CACHE["stat"] == key and _CACHE.get("until", 0) > now:
            return _CACHE["active"]
    data = files.read_json(list_path())
    recs = [d for d in data.get("devices") or [] if isinstance(d, dict)]
    active = frozenset(str(r.get("fingerprint")).lower() for r in recs
                       if _state(r, now) == "active" and r.get("fingerprint"))
    if isinstance(data.get("check"), str):
        active |= {data["check"].lower()}
    # The earliest expiry among them: past it, the set is worked out again.
    until = min((float(r["expires"]) for r in recs if _state(r, now) == "active"),
                default=now + 3600)
    with _LOCK:
        _CACHE.update({"stat": key, "active": active, "until": min(until, now + 3600)})
    return active


# Tells whether fp (the gateway's X-Haskap-Client-Cert header, Caddy's SHA-256 of the client
# certificate) names an active device certificate; notes when that device was last seen.
# Side effects: At most every SEEN_EVERY per device, writes its last_seen to the list.
def device_allowed(fp: str | None, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    fp = str(fp or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", fp) or fp not in _active(now):
        return False
    _SEEN[fp] = now
    if now - _SEEN_WRITTEN.get(fp, 0.0) >= SEEN_EVERY:
        _SEEN_WRITTEN[fp] = now
        try:
            _write_seen(fp, now)
        except OSError:
            log.warning("a device certificate's last use could not be saved")
    return True


# Writes now as the last_seen of the record whose fingerprint is fp.
def _write_seen(fp: str, now: float) -> None:
    with files.locked(list_path()):
        data = files.read_json(list_path())
        devices = [d for d in data.get("devices") or [] if isinstance(d, dict)]
        for d in devices:
            if d.get("fingerprint") == fp:
                d["last_seen"] = now
        files.write_json(list_path(), {**data, "devices": devices})
