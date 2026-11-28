# harness/entries/key_nostr.py
# Purpose: A Nostr private key on a machine (harness.entries.intercept.KeyGate): an account whose
#   key signs each Nostr event itself (Buzz, Hermes Agent's Nostr relay platform: secp256k1
#   BIP-340 Schnorr signatures, NIP-01 events) never sends the key, so the jail there holds a
#   placeholder private key of the same encoding (64 hex digits or a bech32 "nsec"), and here
#   each event it signed with it is signed again with the real key: its pubkey (and every
#   mention of the placeholder's pubkey in its tags and content) becomes the real key's, its
#   id is computed again (NIP-01) and its signature made again (BIP-340). Only an event whose
#   id and signature check out against the placeholder (the jail's own) is signed again; any
#   other is passed as it is, as is an event of a kind not signed again where it goes (KINDS;
#   a NIP-42 AUTH only for the relay the connection is to, a NIP-98 HTTP auth only in the
#   Authorization header of the request it names). Where it goes:
#   * a websocket message to the account's relay (["AUTH", event]: NIP-42; ["EVENT", event]),
#     and the relay's ["OK", id, ...] answer told the id the jail made (so its client sees its
#     own event accepted);
#   * an HTTP request's NIP-98 "Authorization: Nostr <base64 event>" and a JSON body that is an
#     event, or a list holding events.
#   BIP-340 itself is here in plain Python (as upstream's own nostr_auth.py is): sign, verify,
#   x-only public keys; checked against BIP-340's published test vectors
#   (tests/entries/test_machine_keys.py).
# Used by: harness.entries.intercept (plan's stand-in, KeyGate's websocket relay),
#   harness.entries.key_sign (resign), tests/entries/test_machine_keys.py.

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)
_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")


# --- secp256k1 (Jacobian coordinates) ------------------------------------------------------

def _jadd(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x1, y1, z1 = a
    x2, y2, z2 = b
    z1s, z2s = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2s % P, x2 * z1s % P
    s1, s2 = y1 * z2s * z2 % P, y2 * z1s * z1 % P
    if u1 == u2:
        if s1 != s2:
            return None
        return _jdouble(a)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    u1h2 = u1 * h2 % P
    x3 = (r * r - h3 - 2 * u1h2) % P
    y3 = (r * (u1h2 - x3) - s1 * h3) % P
    return x3, y3, h * z1 * z2 % P


def _jdouble(a):
    if a is None:
        return None
    x, y, z = a
    if y == 0:
        return None
    ys = y * y % P
    s = 4 * x * ys % P
    m = 3 * x * x % P
    x3 = (m * m - 2 * s) % P
    return x3, (m * (s - x3) - 8 * ys * ys) % P, 2 * y * z % P


def _mul(k: int, point=G):
    acc, add = None, (point[0], point[1], 1)
    while k:
        if k & 1:
            acc = _jadd(acc, add)
        add = _jdouble(add)
        k >>= 1
    if acc is None:
        return None
    zi = pow(acc[2], P - 2, P)
    return acc[0] * zi * zi % P, acc[1] * zi * zi * zi % P


def _add(a, b):
    got = _jadd(None if a is None else (a[0], a[1], 1), None if b is None else (b[0], b[1], 1))
    if got is None:
        return None
    zi = pow(got[2], P - 2, P)
    return got[0] * zi * zi % P, got[1] * zi * zi * zi % P


def _lift_x(x: int):
    if not 0 <= x < P:
        return None
    c = (pow(x, 3, P) + 7) % P
    y = pow(c, (P + 1) // 4, P)
    if y * y % P != c:
        return None
    return x, y if y % 2 == 0 else P - y


def _tagged(tag: str, data: bytes) -> bytes:
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + data).digest()


# Returns: The x-only public key (32 bytes) of secret ``d``.
def public_key(d: int) -> bytes:
    if not 1 <= d < N:
        raise ValueError("a secp256k1 secret is 1..n-1")
    return _mul(d)[0].to_bytes(32, "big")


# Returns: BIP-340's signature of 32-byte ``msg`` by secret ``d`` (``aux``: its 32 random bytes).
def sign(msg: bytes, d: int, aux: bytes | None = None) -> bytes:
    if len(msg) != 32:
        raise ValueError("BIP-340 signs a 32-byte message here")
    if not 1 <= d < N:
        raise ValueError("a secp256k1 secret is 1..n-1")
    pt = _mul(d)
    d = d if pt[1] % 2 == 0 else N - d
    px = pt[0].to_bytes(32, "big")
    aux = secrets.token_bytes(32) if aux is None else aux
    t = (d ^ int.from_bytes(_tagged("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    k0 = int.from_bytes(_tagged("BIP0340/nonce", t + px + msg), "big") % N
    if k0 == 0:
        raise ValueError("BIP-340 made a zero nonce")
    r = _mul(k0)
    k = k0 if r[1] % 2 == 0 else N - k0
    rx = r[0].to_bytes(32, "big")
    e = int.from_bytes(_tagged("BIP0340/challenge", rx + px + msg), "big") % N
    return rx + ((k + e * d) % N).to_bytes(32, "big")


# Returns: Whether ``sig`` is BIP-340's signature of ``msg`` by x-only public key ``pub``.
def verify(msg: bytes, pub: bytes, sig: bytes) -> bool:
    if len(pub) != 32 or len(sig) != 64:
        return False
    pt = _lift_x(int.from_bytes(pub, "big"))
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if pt is None or r >= P or s >= N:
        return False
    e = int.from_bytes(_tagged("BIP0340/challenge", sig[:32] + pub + msg), "big") % N
    neg = _mul(N - e, pt) if e else None
    got = _add(_mul(s) if s else None, neg)
    return got is not None and got[1] % 2 == 0 and got[0] == r


# --- the key's encodings (hex, NIP-19 nsec) ------------------------------------------------

def _polymod(values) -> int:
    chk = 1
    for v in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i, g in enumerate(_GEN):
            if (top >> i) & 1:
                chk ^= g
    return chk


def _hrp(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _bits(data, frm: int, to: int, pad: bool) -> list[int] | None:
    acc = bits = 0
    out = []
    for v in data:
        acc = (acc << frm) | v
        bits += frm
        while bits >= to:
            bits -= to
            out.append((acc >> bits) & ((1 << to) - 1))
    if pad and bits:
        out.append((acc << (to - bits)) & ((1 << to) - 1))
    elif not pad and (bits >= frm or (acc << (to - bits)) & ((1 << to) - 1)):
        return None
    return out


def _nsec(raw: bytes) -> str:
    data = _bits(raw, 8, 5, True)
    chk = _polymod(_hrp("nsec") + data + [0] * 6) ^ 1
    return "nsec1" + "".join(_CHARSET[d] for d in data + [(chk >> 5 * (5 - i)) & 31
                                                         for i in range(6)])


# Returns: The secret ``value`` holds (64 hex digits, or a bech32 "nsec"); None when it is not
#   a secp256k1 private key in either.
def secret(value: str) -> int | None:
    v = str(value or "").strip()
    raw = None
    if _HEX64.fullmatch(v):
        raw = bytes.fromhex(v)
    elif v.lower().startswith("nsec1") and (v.lower() == v or v.upper() == v):
        low = v.lower()
        try:
            data = [_CHARSET.index(c) for c in low[5:]]
        except ValueError:
            return None
        if len(data) < 7 or _polymod(_hrp("nsec") + data) != 1:
            return None
        got = _bits(data[:-6], 5, 8, False)
        raw = bytes(got) if got is not None and len(got) == 32 else None
    if raw is None:
        return None
    d = int.from_bytes(raw, "big")
    return d if 1 <= d < N else None


# Returns: A private key made now, in the encoding of ``real`` (hex in its case, or nsec): the
#   placeholder of a Nostr key; None when ``real`` is not one.
def placeholder(real: str) -> str | None:
    v = str(real or "").strip()
    if secret(v) is None:
        return None
    while True:
        raw = secrets.token_bytes(32)
        if 1 <= int.from_bytes(raw, "big") < N:
            break
    if _HEX64.fullmatch(v):
        out = raw.hex()
        return out.upper() if v.isupper() else out
    out = _nsec(raw)
    return out.upper() if v.isupper() else out


# --- events -------------------------------------------------------------------------------

# Returns: NIP-01's id (sha256 of its serialization) of ``event``.
def event_id(event: dict) -> bytes:
    data = json.dumps([0, event.get("pubkey"), event.get("created_at"), event.get("kind"),
                       event.get("tags"), event.get("content")], separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).digest()


def _is_event(doc) -> bool:
    return isinstance(doc, dict) and all(k in doc for k in ("id", "pubkey", "sig", "kind")) \
        and isinstance(doc.get("pubkey"), str) and isinstance(doc.get("sig"), str)


def _nostr_swaps(swaps):
    out = []
    for s in swaps:
        if s.kind != "nostr":
            continue
        ph, real = secret(s.placeholder), secret(s.value)
        if ph is not None and real is not None:
            out.append((s, ph, public_key(ph).hex(), real, public_key(real).hex()))
    return out


def _swap_text(value, before: str, after: str):
    if isinstance(value, str):
        return value.replace(before, after)
    if isinstance(value, list):
        return [_swap_text(v, before, after) for v in value]
    return value


# The event kinds signed again anywhere: what a chat bot posts (NIP-01's metadata and notes,
# NIP-04 and NIP-17's direct messages and their seals, NIP-09 deletions, NIP-18 reposts, NIP-25
# reactions, NIP-29's group chat, its threads and replies and its moderation, NIP-22 comments)
# and Buzz's own kinds (40000 and up, its forum posts and comments 45001 and 45003 among them,
# as buzz-cli sends them). Never others: a real-signed event of a kind that is a
# credential somewhere (a NIP-46 signer's request, NIP-47 wallet requests, a zap request) is
# not made here.
KINDS = frozenset({0, 1, 4, 5, 6, 7, 9, 10, 11, 12, 13, 14, 15, 16, 1111, *range(9000, 9031),
                   *range(40000, 50000)})
# NIP-42's relay AUTH and NIP-98's HTTP auth: signed again only bound to where they go (_bound).
AUTH_KIND, HTTP_KIND = 22242, 27235
# Blossom's upload auth (BUD-01, buzz-cli's file uploads): signed again only in an
# Authorization header, which goes to the account's own server alone (never in a message or
# a body, which a relay hands anyone who asks for its author's events).
HEADER_KINDS = frozenset({24242})


# Returns: The values of ``event``'s tags named ``name``.
def _tag(event: dict, name: str) -> list[str]:
    tags = event.get("tags") if isinstance(event.get("tags"), list) else []
    return [str(t[1]) for t in tags if isinstance(t, list) and len(t) >= 2 and t[0] == name]


# Returns: Whether ``event`` is of a kind signed again here (KINDS), or is the AUTH (NIP-42) or
#   HTTP auth (NIP-98) of where it goes, ``bound``: {"relay": the host of the relay the
#   connection is to} for an AUTH message; {"url": the request's URL, "method": its method}
#   for an Authorization header. Else (an AUTH for another relay, an HTTP auth for another
#   request, or either in a body or an EVENT message) not.
def _bound(event: dict, bound: dict) -> bool:
    from urllib.parse import urlsplit

    kind = event.get("kind")
    if type(kind) is not int:
        return False
    if kind in KINDS or (kind in HEADER_KINDS and bool(bound.get("url"))):
        return True
    try:
        if kind == AUTH_KIND and bound.get("relay"):
            relay = _tag(event, "relay")
            return len(relay) == 1 and (urlsplit(relay[0]).hostname or "") == bound["relay"]
        if kind == HTTP_KIND and bound.get("url"):
            u, method = _tag(event, "u"), _tag(event, "method")
            if len(u) != 1 or len(method) != 1 or method[0].upper() != bound["method"].upper():
                return False
            got, want = urlsplit(u[0]), urlsplit(bound["url"])
            return (got.scheme.lower(), got.hostname, got.path or "/", got.query) == \
                (want.scheme.lower(), want.hostname, want.path or "/", want.query)
    except ValueError:
        return False
    return False


# Returns: ``event`` signed again with the real key of the swap whose placeholder signed it (its
#   id and signature checked first), or None when none did, or when it is not of a kind signed
#   again where it goes (_bound, given ``bound``). ``ids`` is told {real id: the id the jail
#   made}.
def resign_event(event: dict, swaps, used, ids: dict | None = None,
                 bound: dict | None = None) -> dict | None:
    if not _is_event(event) or not _bound(event, bound or {}):
        return None
    for s, _ph, ph_pub, real, real_pub in _nostr_swaps(swaps):
        if event["pubkey"].lower() != ph_pub:
            continue
        mine = event_id(event)
        try:
            ok = mine.hex() == str(event["id"]).lower() and verify(
                mine, bytes.fromhex(ph_pub), bytes.fromhex(event["sig"]))
        except ValueError:
            ok = False
        if not ok:
            return None
        out = dict(event)
        out["pubkey"] = real_pub
        out["tags"] = _swap_text(event.get("tags"), ph_pub, real_pub)
        out["content"] = _swap_text(event.get("content"), ph_pub, real_pub)
        made = event_id(out)
        out["id"] = made.hex()
        out["sig"] = sign(made, real).hex()
        if ids is not None:
            ids[out["id"]] = str(event["id"])
        used.append((s.account, "signature"))
        return out
    return None


def _dump(doc) -> bytes:
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


# Returns: A websocket text message from the jail to the relay (on host ``host``) with each
#   event it signed with a placeholder (["AUTH", event] for that relay, ["EVENT", event])
#   signed again; else as it was.
def client_message(payload: bytes, swaps, used, ids: dict, host: str = "") -> bytes:
    if b'"pubkey"' not in payload or not _nostr_swaps(swaps):
        return payload
    try:
        doc = json.loads(payload)
    except ValueError:
        return payload
    if not (isinstance(doc, list) and len(doc) >= 2 and doc[0] in ("AUTH", "EVENT")):
        return payload
    got = resign_event(doc[-1], swaps, used, ids,
                       {"relay": host.lower().rstrip(".")} if doc[0] == "AUTH" else {})
    if got is None:
        return payload
    return _dump([*doc[:-1], got])


# Returns: A websocket text message from the relay with the id of an event signed again here
#   in its ["OK", id, ...] answer told as the jail made it; else as it was.
def server_message(payload: bytes, ids: dict) -> bytes:
    if not ids or not payload.startswith(b'["OK"'):
        return payload
    try:
        doc = json.loads(payload)
    except ValueError:
        return payload
    if isinstance(doc, list) and len(doc) >= 2 and doc[1] in ids:
        return _dump([doc[0], ids[doc[1]], *doc[2:]])
    return payload


# Returns: An HTTP header's value with a NIP-98 "Nostr <base64 event>" signed again when it is
#   for this request (``url``, ``method``); else as it was.
def header(value: str, swaps, used, url: str = "", method: str = "") -> str:
    if value[:6].lower() != "nostr ":
        return value
    try:
        event = json.loads(base64.b64decode(value[6:].strip(), validate=True))
    except (binascii.Error, ValueError):
        return value
    got = resign_event(event, swaps, used, bound={"url": url, "method": method})
    if got is None:
        return value
    return value[:6] + base64.b64encode(_dump(got)).decode("ascii")


# Returns: A JSON request body that is an event (or a list holding events) with each the jail
#   signed signed again; else as it was.
def body(data: bytes, swaps, used) -> bytes:
    if b'"pubkey"' not in data or not _nostr_swaps(swaps):
        return data
    try:
        doc = json.loads(data)
    except ValueError:
        return data
    if _is_event(doc):
        got = resign_event(doc, swaps, used)
        return data if got is None else _dump(got)
    if isinstance(doc, list):
        changed = False
        out = []
        for item in doc:
            got = resign_event(item, swaps, used) if _is_event(item) else None
            changed = changed or got is not None
            out.append(got if got is not None else item)
        return _dump(out) if changed else data
    return data
