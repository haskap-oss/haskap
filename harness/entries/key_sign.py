# harness/entries/key_sign.py
# Purpose: The account keys a service never sees in a request, because the client signs each
#   request with the key itself (harness.entries.intercept.KeyGate, a run on a machine): the
#   jail there signs with its placeholder; here the signature is checked against the
#   placeholder (so only a request the jail itself signed is signed again) and the request is
#   signed again with the real key, everything else as the jail sent it (a SigV4 or TC3
#   signature only over the connection's own host, and never for a service that makes
#   credentials: _scoped). Three forms:
#   * AWS Signature Version 4 (Authorization: AWS4-HMAC-SHA256 ...: SageMaker), its signed
#     headers as the jail listed them, its payload hash its x-amz-content-sha256 or the body's;
#     an aws-chunked body's chunk and trailer signatures (STREAMING-AWS4-HMAC-SHA256-PAYLOAD),
#     chained from it; and a presigned URL's X-Amz-Signature (presigned). A body too large to
#     read whole is signed again as it passes (intercept._signed_large): from its fields alone
#     when they declare its hash, chunk by chunk (stream_aws_chunked), or spooled while hashed;
#     and a presigned URL the jail wrote into what it hands the person is signed again here
#     when what it wrote is brought back (resign_urls, intercept.resign_outputs);
#   * Tencent Cloud's TC3-HMAC-SHA256 (Hunyuan3D, Machine Translation);
#   * a JSON Web Token: HS256 made with the placeholder as its secret (Kling's access token),
#     or RS256/ES256 made with a placeholder private key that stands for the real one (a Google
#     service account's JWT-bearer grant to oauth2.googleapis.com and its self-signed access
#     tokens; any account whose key is a PEM private key), in an Authorization Bearer header or
#     a form or JSON body's ``assertion``;
#   * a Nostr event (secp256k1 BIP-340, harness.entries.key_nostr): NIP-98's "Authorization:
#     Nostr" and a JSON body that is an event.
# Used by: harness.entries.intercept (KeyGate._exchange, _signed_large, resign_outputs),
#   tests/entries/test_machine_keys.py.

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import posixpath
import re
from urllib.parse import parse_qsl, quote, unquote, unquote_plus

_SIGV4 = re.compile(r"AWS4-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*"
                    r"Signature=([0-9a-f]{64})")
_TC3 = re.compile(r"TC3-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*"
                  r"Signature=([0-9a-f]{64})")
_JWT = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*$")


# Returns: Whether any of ``swaps`` needs its requests signed again (a signing service, or a
#   key that is a private key).
def signs(swaps) -> bool:
    return any(s.service.sign or s.kind in ("pem", "nostr") for s in swaps)


# Returns: (headers, body) of a request the jail sent as ``method`` ``target`` with ``before``
#   (its headers) and ``body_before``, after its placeholders were replaced (``target_after``,
#   ``after``, ``body_after``), signed again with the real keys of ``swaps`` where the jail signed it with
#   their placeholders; noted in ``used``. A signature that does not check out is left as it
#   is (the service refuses it, as it would any bad signature). ``digest``: the body's SHA-256
#   (hex) when it is not in memory (spooled: a body too large to read whole), for a signature
#   over it that its fields do not declare (no x-amz-content-sha256). ``host``: the host the
#   connection is to; a SigV4 or TC3 signature is made again only over that host (_scoped).
def resign(swaps, method: str, target: str, target_after: str, before, after,
           body_before: bytes, body_after: bytes, used, digest: str = "", *,
           host: str) -> tuple[list, bytes]:
    headers = list(after)
    streamed = None
    for i, (k, v) in enumerate(headers):
        low = k.lower()
        if low == "authorization" and v.startswith("AWS4-HMAC-SHA256"):
            for s in swaps:
                if s.service.sign == "sigv4":
                    got = _sigv4(v, s, method, target, target_after, before, after, body_before,
                                 body_after, digest, host)
                    if got:
                        headers[i] = (k, got)
                        used.append((s.account, "signature"))
                        if _field(after, "x-amz-content-sha256").startswith(_STREAMING) \
                                and body_after:
                            # Its body's chunks, each signed in a chain from this signature.
                            m = _SIGV4.search(got)
                            chunks = aws_chunked(body_after, s.value, m.group(1).split("/"),
                                                 _field(after, "x-amz-date"), m.group(3))
                            if chunks is not None:
                                streamed = chunks
                        break
        elif low == "authorization" and v.startswith("TC3-HMAC-SHA256"):
            for s in swaps:
                if s.service.sign == "tc3":
                    got = _tc3(v, s, method, target, target_after, before, after, body_before,
                               body_after, digest, host)
                    if got:
                        headers[i] = (k, got)
                        used.append((s.account, "signature"))
                        break
        elif low == "authorization" and v.startswith("SharedKey "):
            for s in swaps:
                if s.service.sign == "sharedkey":
                    got = _sharedkey(v, s, method, target, target_after, before, after)
                    if got:
                        headers[i] = (k, got)
                        used.append((s.account, "signature"))
                        break
        elif low == "authorization" and v[:7].lower() == "bearer " and _JWT.match(v[7:].strip()):
            got = _jwt(v[7:].strip(), swaps, used)
            if got:
                headers[i] = (k, v[:7] + got)
        elif low == "authorization" and v[:6].lower() == "nostr ":
            from harness.entries import key_nostr

            headers[i] = (k, key_nostr.header(v, swaps, used, f"https://{host}{target}",
                                              method))
    body = body_after if streamed is None else streamed
    if any(s.kind == "nostr" for s in swaps) and b'"pubkey"' in body:
        # A Nostr event (or a list holding events) in a JSON body: signed again.
        from harness.entries import key_nostr

        got = key_nostr.body(body, swaps, used)
        if got != body:
            body = got
            headers = [(k, str(len(body)) if k.lower() == "content-length" else v)
                       for k, v in headers]
    if b"assertion" in body:
        ctype = next((v for k, v in headers if k.lower() == "content-type"), "")
        body = _assertion(body, ctype, swaps, used)
        if body != body_after:
            headers = [(k, str(len(body)) if k.lower() == "content-length" else v)
                       for k, v in headers]
    return headers, body


# The credential-scope services, by signature form, whose requests make credentials of their own
# (a session token, an access key, a role's or a federated user's keys): never signed again
# here, whatever the account (the jail would be given keys that no placeholder stands for).
_MINTING = {"sigv4": frozenset({"sts", "iam", "sso", "sso-oidc", "sso-oauth", "cognito-identity",
                                "signin"}),
            "tc3": frozenset({"sts", "cam"})}


# Returns: Whether a request signed (``form``: "sigv4", "tc3") for credential-scope service
#   ``service`` over headers ``signed`` of ``headers`` may be signed again on a connection to
#   ``host``: not a service that makes credentials (_MINTING), and its own host header signed
#   and naming ``host`` itself (not another the signature would be good for).
def _scoped(form: str, service: str, signed: list[str], headers, host: str) -> bool:
    if service.lower() in _MINTING[form] or "host" not in signed:
        return False
    given = _field(headers, "host").strip().lower()
    given = re.sub(r":[0-9]+$", "", given).rstrip(".")
    return bool(host) and given == host.lower().rstrip(".")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _field(headers, name: str) -> str:
    return next((v for k, v in headers if k.lower() == name), "")


# Returns: The canonical query of ``query`` (each name and value encoded as SigV4 and TC3 do,
#   sorted).
def _canonical_query(query: str) -> str:
    pairs = parse_qsl(query, keep_blank_values=True)
    enc = sorted((quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in pairs)
    return "&".join(f"{k}={v}" for k, v in enc)


def _canonical_headers(headers, signed: list[str], lower: bool = False) -> str:
    out = []
    for name in signed:
        values = [v for k, v in headers if k.lower() == name]
        value = ",".join(" ".join(x.split()) for x in values)
        # (TC3 takes each value in lower case too, as Tencent documents it.)
        out.append(f"{name}:{value.lower() if lower else value}\n")
    return "".join(out)


# Returns: The SigV4 signature of a request with secret ``secret`` (the canonical request as AWS
#   documents it: its path encoded again for every service but S3, its query sorted, its signed
#   headers as listed, its payload hash).
def _sigv4_signature(secret: str, scope: list[str], signed: list[str], method: str,
                     target: str, headers, body: bytes, *, when: str = "", payload: str = "",
                     presigned: bool = False) -> str:
    path, _, query = target.partition("?")
    if presigned:
        # A presigned URL's own signature is not part of what it signs.
        query = "&".join(p for p in query.split("&")
                         if unquote_plus(p.partition("=")[0]) != "X-Amz-Signature")
    service = scope[3]
    if service == "s3":
        uri = path or "/"
    else:
        norm = posixpath.normpath(unquote(path or "/")) if path not in ("", "/") else "/"
        if path.endswith("/") and norm != "/":
            norm += "/"
        uri = quote(quote(norm, safe="/~"), safe="/~")
    payload = payload or _field(headers, "x-amz-content-sha256") or _sha(body)
    canonical = "\n".join([method, uri, _canonical_query(query),
                           _canonical_headers(headers, signed), ";".join(signed), payload])
    when = when or _field(headers, "x-amz-date")
    to_sign = "\n".join(["AWS4-HMAC-SHA256", when, "/".join(scope[1:]), _sha(canonical.encode())])
    return hmac.new(_sigv4_key(secret, scope), to_sign.encode("utf-8"),
                    hashlib.sha256).hexdigest()


# Returns: SigV4's signing key of ``secret`` for credential scope ``scope``.
def _sigv4_key(secret: str, scope: list[str]) -> bytes:
    k = _hmac(("AWS4" + secret).encode("utf-8"), scope[1])
    for part in (scope[2], scope[3], "aws4_request"):
        k = _hmac(k, part)
    return k


_STREAMING = "STREAMING-AWS4-HMAC-SHA256-PAYLOAD"
_CHUNK = re.compile(rb"([0-9a-fA-F]+);chunk-signature=([0-9a-f]{64})\r\n")
_EMPTY_SHA = hashlib.sha256(b"").hexdigest()


# Returns: An aws-chunked body (x-amz-content-sha256 STREAMING-AWS4-HMAC-SHA256-PAYLOAD, or its
#   -TRAILER form) with each chunk's signature (and the trailer's) made again with ``secret``,
#   chained from the request's own signature ``seed`` as AWS documents it (S3's "Transferring
#   payload in multiple chunks"); None when it is not such a body.
def aws_chunked(body: bytes, secret: str, scope: list[str], when: str, seed: str):
    key, where = _sigv4_key(secret, scope), "/".join(scope[1:])
    out, at, prev = [], 0, seed
    while True:
        m = _CHUNK.match(body, at)
        if not m:
            return None
        size = int(m.group(1), 16)
        data = body[m.end():m.end() + size]
        if len(data) != size:
            return None
        to_sign = "\n".join(["AWS4-HMAC-SHA256-PAYLOAD", when, where, prev, _EMPTY_SHA,
                             _sha(data)])
        prev = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
        out.append(m.group(1) + b";chunk-signature=" + prev.encode() + b"\r\n" + data)
        at = m.end() + size
        if size == 0:
            break
        if body[at:at + 2] != b"\r\n":
            return None
        out.append(b"\r\n")
        at += 2
    return b"".join(out) + _trailer(body[at:], key, where, when, prev)


# Returns: What follows an aws-chunked body's last chunk (``rest``: its trailing headers, a
#   checksum, and their signature, or the closing CRLF alone) with the trailer's signature made
#   again with signing key ``key``, chained from the last chunk's signature ``prev``.
def _trailer(rest: bytes, key: bytes, where: str, when: str, prev: str) -> bytes:
    if rest.startswith(b"\r\n") and b"x-amz-trailer-signature:" not in rest:
        return rest
    lines = rest.split(b"\r\n")
    trailers = [ln for ln in lines if ln and b":" in ln
                and not ln.lower().startswith(b"x-amz-trailer-signature:")]
    canonical = b"".join(k.strip().lower() + b":" + v.strip() + b"\n"
                         for k, _, v in (ln.partition(b":") for ln in trailers))
    to_sign = "\n".join(["AWS4-HMAC-SHA256-TRAILER", when, where, prev, _sha(canonical)])
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    signed = [ln if not ln.lower().startswith(b"x-amz-trailer-signature:")
              else b"x-amz-trailer-signature:" + sig.encode() for ln in lines]
    return b"\r\n".join(signed)


# The most of one aws-chunked chunk (or of a body being hashed) kept in memory; the rest of a
# larger one is spooled to a file while it is hashed.
MEMORY_CHUNK = 8 * 1024 * 1024


# Returns: (the SHA-256, hex, of ``n`` bytes read from buffered ``f``, those bytes: in memory up
#   to MEMORY_CHUNK, else an unnamed file in folder ``spool`` holding them, at its start).
# Errors: OSError when ``f`` ends first.
def take(f, n: int, spool) -> tuple[str, object]:
    import tempfile

    h = hashlib.sha256()
    if n <= MEMORY_CHUNK:
        data = f.read(n) if n else b""
        if len(data) != n:
            raise OSError("closed")
        h.update(data)
        return h.hexdigest(), data
    out = tempfile.TemporaryFile(dir=spool)  # noqa: SIM115 - returned, closed by give()
    left = n
    try:
        while left:
            data = f.read1(min(left, 1 << 20))
            if not data:
                raise OSError("closed")
            h.update(data)
            out.write(data)
            left -= len(data)
        out.seek(0)
    except BaseException:
        out.close()
        raise
    return h.hexdigest(), out


# Sends ``got`` (bytes, or a file take() spooled, closed once sent) to socket ``to``.
def give(got, to) -> None:
    if isinstance(got, (bytes, bytearray)):
        to.sendall(got)
        return
    try:
        while True:
            data = got.read(1 << 20)
            if not data:
                return
            to.sendall(data)
    finally:
        got.close()


# Sends an aws-chunked body (STREAMING-AWS4-HMAC-SHA256-PAYLOAD, or its -TRAILER form) of
# ``length`` bytes from buffered ``f`` on to socket ``to`` as it comes, each chunk's signature
# (and the trailer's) made again with ``secret`` in a chain from the request's own signature
# ``seed``, as aws_chunked does for a body read whole: one chunk held at a time (spooled in
# ``spool`` past MEMORY_CHUNK). Whatever does not read as such a body is sent on as it is, from
# there (the service refuses it). ``length`` -1: the body is all ``f`` holds (one in HTTP
# chunks, ``f`` reading it unframed: intercept._Unchunked), however long.
# Errors: OSError when ``f`` ends first; ValueError for a trailer longer than a head may be.
def stream_aws_chunked(f, to, length: int, secret: str, scope: list[str], when: str,
                       seed: str, spool) -> None:
    key, where = _sigv4_key(secret, scope), "/".join(scope[1:])
    until_end = length < 0
    prev, left = seed, (1 << 62 if until_end else length)
    while left > 0:
        line = f.readline(min(left, 1024))
        left -= len(line)
        m = _CHUNK.fullmatch(line)
        size = int(m.group(1), 16) if m else -1
        if m is None or size > left:
            # Not a chunk as aws-chunked frames one: the rest as it is.
            to.sendall(line)
            while left > 0:
                data = f.read1(min(left, 1 << 20))
                if not data:
                    if until_end:
                        return
                    raise OSError("closed")
                to.sendall(data)
                left -= len(data)
            return
        digest, data = take(f, size, spool)
        left -= size
        to_sign = f"AWS4-HMAC-SHA256-PAYLOAD\n{when}\n{where}\n{prev}\n{_EMPTY_SHA}\n{digest}"
        prev = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
        to.sendall(m.group(1) + b";chunk-signature=" + prev.encode() + b"\r\n")
        give(data, to)
        if size == 0:
            break
        end = f.read(2)
        left -= len(end)
        to.sendall(end)
    if until_end:
        rest = f.read(65537)
        if len(rest) > 65536:
            raise ValueError("an aws-chunked trailer longer than a head may be")
        to.sendall(_trailer(rest, key, where, when, prev))
        return
    if left > 65536:
        raise ValueError("an aws-chunked trailer longer than a head may be")
    rest = f.read(left) if left > 0 else b""
    if len(rest) != max(0, left):
        raise OSError("closed")
    to.sendall(_trailer(rest, key, where, when, prev))


# Returns: ``target_after`` (a request's target, its placeholders replaced) with a SigV4
#   presigned URL's X-Amz-Signature made again with the real secret of the swap whose
#   placeholder made it (checked against the jail's first: ``target`` as it sent it); else as it
#   was. Its payload is S3's UNSIGNED-PAYLOAD, or the body's hash, whichever the jail signed.
def presigned(swaps, method: str, target: str, target_after: str, before, after,
              body: bytes, used, digest: str = "", *, host: str) -> str:
    if "X-Amz-Signature=" not in target or "X-Amz-Credential=" not in target:
        return target_after
    q = dict(parse_qsl(target.partition("?")[2], keep_blank_values=True))
    if q.get("X-Amz-Algorithm") != "AWS4-HMAC-SHA256":
        return target_after
    scope = q.get("X-Amz-Credential", "").split("/")
    signed = q.get("X-Amz-SignedHeaders", "host").split(";")
    sig, when = q.get("X-Amz-Signature", ""), q.get("X-Amz-Date", "")
    if len(scope) != 5 or scope[4] != "aws4_request" or not re.fullmatch(r"[0-9a-f]{64}", sig):
        return target_after
    if not _scoped("sigv4", scope[3], signed, before, host):
        return target_after
    for s in swaps:
        if s.service.sign != "sigv4":
            continue
        for payload in ("UNSIGNED-PAYLOAD", digest or _sha(body)):
            mine = _sigv4_signature(s.placeholder, scope, signed, method, target, before, body,
                                    when=when, payload=payload, presigned=True)
            if hmac.compare_digest(mine, sig):
                real = _sigv4_signature(s.value, scope, signed, method, target_after, after,
                                        body, when=when, payload=payload, presigned=True)
                used.append((s.account, "signature"))
                return re.sub(r"(X-Amz-Signature=)[0-9a-f]{64}",
                              lambda m, r=real: m.group(1) + r, target_after)
    return target_after


def _sigv4(value: str, s, method, target, target_after, before, after, body_before,
           body_after, digest: str, host: str) -> str:
    m = _SIGV4.search(value)
    if not m:
        return ""
    scope = m.group(1).split("/")
    if len(scope) != 5 or scope[4] != "aws4_request":
        return ""
    signed = m.group(2).split(";")
    if not _scoped("sigv4", scope[3], signed, before, host):
        return ""
    # (A digest given stands for the body only where its fields declare no payload hash.)
    payload = "" if _field(after, "x-amz-content-sha256") else digest
    mine = _sigv4_signature(s.placeholder, scope, signed, method, target, before, body_before,
                            payload=payload)
    if not hmac.compare_digest(mine, m.group(3)):
        return ""
    real = _sigv4_signature(s.value, scope, signed, method, target_after, after, body_after,
                            payload=payload)
    return value[:m.start(3)] + real + value[m.end(3):]


def _tc3_signature(secret: str, scope: list[str], signed: list[str], method: str, target: str,
                   headers, body: bytes, digest: str = "") -> str:
    path, _, query = target.partition("?")
    canonical = "\n".join([method, path or "/", query,
                           _canonical_headers(headers, signed, lower=True),
                           ";".join(signed), digest or _sha(body)])
    date, service = scope[1], scope[2]
    stamp = _field(headers, "x-tc-timestamp")
    to_sign = "\n".join(["TC3-HMAC-SHA256", stamp, "/".join(scope[1:]),
                         _sha(canonical.encode())])
    k = _hmac(("TC3" + secret).encode("utf-8"), date)
    k = _hmac(k, service)
    k = _hmac(k, "tc3_request")
    return hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()


def _tc3(value: str, s, method, target, target_after, before, after, body_before,
         body_after, digest: str, host: str) -> str:
    m = _TC3.search(value)
    if not m:
        return ""
    scope = m.group(1).split("/")
    if len(scope) != 4 or scope[3] != "tc3_request":
        return ""
    signed = m.group(2).split(";")
    if not _scoped("tc3", scope[2], signed, before, host):
        return ""
    mine = _tc3_signature(s.placeholder, scope, signed, method, target, before, body_before,
                          digest)
    if not hmac.compare_digest(mine, m.group(3)):
        return ""
    real = _tc3_signature(s.value, scope, signed, method, target_after, after, body_after,
                          digest)
    return value[:m.start(3)] + real + value[m.end(3):]


# The fields of a token request that hold a JWT the client signed with its key.
_ASSERTIONS = ("assertion", "client_assertion")


# Returns: The SharedKey string-to-sign of a request to Azure Storage (Blob, Queue, File, Table
#   take the same; "Authorize with Shared Key"), for account ``account``, in each way a client
#   may make it: its first fields in the documented order (Content-Encoding, then
#   Content-Language) or the JavaScript SDK's (StorageSharedKeyCredentialPolicy: Language
#   first; the two differ only when both are set), its x-ms- fields sorted by name as bytes or
#   with hyphens weighed last (the SDKs' culture-aware comparer, SharedKeyComparator: the two
#   differ only where a hyphen decides), its query's values decoded, every parameter (as
#   documented, several values joined by commas) or only those with one "=" and a value (the
#   JavaScript SDK's getURLQueries).
def _sharedkey_strings(method: str, target: str, headers, account: str) -> list[str]:
    def field(name: str) -> str:
        v = _field(headers, name)
        return "" if name == "content-length" and v == "0" else v

    rest = ["content-length", "content-md5", "content-type", "date", "if-modified-since",
            "if-match", "if-none-match", "if-unmodified-since", "range"]
    firsts = [[field("content-encoding"), field("content-language")],
              [field("content-language"), field("content-encoding")]]
    names = list(dict.fromkeys(k.lower() for k, _ in headers if k.lower().startswith("x-ms-")))
    orders = [sorted(names), sorted(names, key=lambda n: (n.replace("-", ""), n))]
    path, _, query = target.partition("?")
    whole: dict[str, list[str]] = {}
    for k, v in parse_qsl(query, keep_blank_values=True):
        whole.setdefault(k.lower(), []).append(v)
    js: dict[str, str] = {}
    for part in query.split("&") if query else ():
        if part.count("=") == 1 and part.index("=") > 0 and not part.endswith("="):
            k, v = part.split("=")
            js[k.lower()] = unquote(v)
    resources = ["".join([f"/{account}{path or '/'}",
                          *(f"\n{k}:{','.join(sorted(v))}" for k, v in sorted(whole.items()))]),
                 "".join([f"/{account}{path or '/'}",
                          *(f"\n{k}:{v}" for k, v in sorted(js.items()))])]
    out = []
    for first in firsts:
        for order in orders:
            canonical = "".join(f"{n}:{_field(headers, n).strip()}\n" for n in order)
            for resource in resources:
                # (Each form in the same place for any request: one sent on is made the same way.)
                out.append("\n".join([method.upper(), *first, *(field(n) for n in rest)])
                           + "\n" + canonical + resource)
    return out


# Returns: An Azure Storage SharedKey Authorization value ``value`` ("SharedKey account:sig")
#   made again with the real account key of swap ``s`` (base64, as its connection string
#   holds it) when the jail made it with the placeholder (checked first, over the request as
#   it sent it: ``before``), over the request as it goes on (``after``); else "".
def _sharedkey(value: str, s, method, target, target_after, before, after) -> str:
    account, sep, sig = value[len("SharedKey "):].strip().partition(":")
    if not sep or not account:
        return ""
    try:
        mine_key = base64.b64decode(s.placeholder, validate=True)
        real_key = base64.b64decode(s.value, validate=True)
        given = base64.b64decode(sig, validate=True)
    except (ValueError, TypeError):
        return ""
    ours = _sharedkey_strings(method, target, before, account)
    for i, text in enumerate(ours):
        if hmac.compare_digest(hmac.new(mine_key, text.encode("utf-8"), hashlib.sha256).digest(),
                               given):
            # (The same form of string-to-sign, over the request as it goes on.)
            again = _sharedkey_strings(method, target_after, after, account)[i]
            real = hmac.new(real_key, again.encode("utf-8"), hashlib.sha256).digest()
            return f"SharedKey {account}:{base64.b64encode(real).decode('ascii')}"
    return ""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# Returns: ``token`` signed again with the real key of the swap whose placeholder signed it (its
#   header and claims as the jail made them), or "" when none did.
def _jwt(token: str, swaps, used) -> str:
    try:
        head_b64, claims_b64, sig_b64 = token.split(".")
        head = json.loads(_unb64(head_b64))
        sig = _unb64(sig_b64)
    except (ValueError, TypeError):
        return ""
    alg = str(head.get("alg") or "")
    signing = f"{head_b64}.{claims_b64}".encode("ascii")
    for s in swaps:
        if alg == "HS256" and s.kind == "text" and s.service.sign == "jwt":
            want = hmac.new(s.placeholder.encode("utf-8"), signing, hashlib.sha256).digest()
            if hmac.compare_digest(want, sig):
                real = hmac.new(s.value.encode("utf-8"), signing, hashlib.sha256).digest()
                used.append((s.account, "signature"))
                return f"{head_b64}.{claims_b64}.{_b64(real)}"
        elif alg in ("RS256", "PS256", "ES256") and s.kind == "pem":
            if _verify(s.placeholder, alg, signing, sig):
                used.append((s.account, "signature"))
                return f"{head_b64}.{claims_b64}.{_b64(_sign(s.value, alg, signing))}"
    return ""


def _key(pem: str):
    from cryptography.hazmat.primitives import serialization

    return serialization.load_pem_private_key(pem.encode("utf-8"), password=None)


def _verify(pem: str, alg: str, data: bytes, sig: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, utils

    try:
        pub = _key(pem).public_key()
        if alg == "RS256":
            pub.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
        elif alg == "PS256":
            pub.verify(sig, data, padding.PSS(padding.MGF1(hashes.SHA256()),
                                              padding.PSS.AUTO), hashes.SHA256())
        else:
            half = len(sig) // 2
            der = utils.encode_dss_signature(int.from_bytes(sig[:half], "big"),
                                             int.from_bytes(sig[half:], "big"))
            pub.verify(der, data, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _sign(pem: str, alg: str, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, utils

    key = _key(pem)
    if alg == "RS256":
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    if alg == "PS256":
        # (Its salt the hash's length, as JWA's PS256 and jsonwebtoken make it.)
        return key.sign(data, padding.PSS(padding.MGF1(hashes.SHA256()),
                                          padding.PSS.DIGEST_LENGTH), hashes.SHA256())
    r, s = utils.decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
    size = (key.curve.key_size + 7) // 8
    return r.to_bytes(size, "big") + s.to_bytes(size, "big")


# Returns: ``body`` with its ``assertion`` (a JWT-bearer grant's, RFC 7523) signed again with the
#   real key, in a form or a JSON body; and a client's own assertion (``client_assertion``,
#   RFC 7523 section 2.2: MSAL's for an Entra app's certificate) likewise.
def _assertion(body: bytes, ctype: str, swaps, used) -> bytes:
    if "json" in ctype.lower():
        try:
            doc = json.loads(body)
        except ValueError:
            return body
        for name in _ASSERTIONS:
            if isinstance(doc, dict) and isinstance(doc.get(name), str):
                got = _jwt(doc[name], swaps, used)
                if got:
                    body = body.replace(doc[name].encode(), got.encode())
        return body
    pairs = body.split(b"&")
    for i, pair in enumerate(pairs):
        k, eq, v = pair.partition(b"=")
        if eq and unquote_plus(k.decode("latin-1")) in _ASSERTIONS:
            got = _jwt(unquote_plus(v.decode("latin-1")), swaps, used)
            if got:
                pairs[i] = k + b"=" + got.encode("ascii")
    return b"&".join(pairs)


# Returns: A private key of the same kind as PEM ``real`` (RSA of its size, or EC on its curve),
#   made now, as PKCS#8 PEM: the placeholder of a key that is itself a private key.
def placeholder_pem(real: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    key = _key(real)
    if isinstance(key, rsa.RSAPrivateKey):
        made = rsa.generate_private_key(public_exponent=65537, key_size=key.key_size)
    elif isinstance(key, ec.EllipticCurvePrivateKey):
        made = ec.generate_private_key(key.curve)
    else:
        raise TypeError("not an RSA or EC private key")
    return made.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode("ascii")


# A SigV4 presigned URL in a file (its query up to its signature, and what follows it), plain or
# with its "&" written "&amp;" (HTML).
_PRESIGNED_URL = re.compile(
    rb"https://([A-Za-z0-9.-]+(?::[0-9]{1,5})?)(/[^\s\"'<>\\`?]*\?[^\s\"'<>\\`]*?"
    rb"X-Amz-Signature=)([0-9a-f]{64})((?:&(?:amp;)?[A-Za-z0-9._~%-]+=[A-Za-z0-9._~%-]*)*)")
# The methods a presigned URL handed on may have been signed for.
_URL_METHODS = ("GET", "HEAD", "PUT", "POST", "DELETE")


# The most headers beyond its host a presigned URL handed on may be signed over, and the most
# ways of reading their values tried, for it to be signed again (resign_urls).
_URL_HEADERS, _URL_TRIES = 6, 64


# Returns: The values ``data`` gives header ``name`` (as a JSON member, a curl -H, a YAML or
#   HTTP field, a form field: "name": "value", name: value, name=value), each also cut at its
#   first comma, in order, at most 8: what a URL signed over that header is sent with, as what
#   the run wrote says (only the one the jail signed checks out).
def _header_values(data: bytes, name: str) -> list[str]:
    pat = re.compile(rb"(?i)(?<![A-Za-z0-9-])" + re.escape(name.encode()) +
                     rb"[\"']?\s*[:=]\s*[\"']?([^\"'\r\n<>{}]{0,512})")
    out: list[str] = []
    for m in pat.finditer(data):
        v = m.group(1).decode("utf-8", "replace").strip().rstrip(",;").strip()
        for one in (v, v.split(",", 1)[0].strip()):
            if one not in out:
                out.append(one)
        if len(out) >= 8:
            break
    return out[:8]


# Returns: (``data`` with each SigV4 presigned URL in it that the jail signed with a placeholder
#   of ``swaps`` signed again with the real secret, the same URL otherwise, each byte elsewhere
#   unchanged; what was signed: [(account, host, method, path, valid until: a Unix time)]).
#   Only a URL whose placeholder signature checks out (for one of _URL_METHODS, its signed
#   headers its host, and any others (at most _URL_HEADERS) with values what the run wrote
#   gives them (_header_values: the one the jail signed checks out, so the URL is signed again
#   for exactly those), its payload S3's UNSIGNED-PAYLOAD or an empty body's), on a host of
#   its account's service, and not yet expired at ``now`` (its X-Amz-Date and X-Amz-Expires);
#   its method, headers, payload and expiry are the jail's, so the URL is good for exactly the
#   one request the jail made it for, for as long as it said, and never longer. Each URL left
#   as it is that is signed over headers whose values ``data`` does not give, by one of the
#   accounts' own access key ids (a swap's plain setting), on its hosts and not yet expired,
#   is added to ``left`` as (account, host, [those headers' names], valid until): what the
#   jail signed it with cannot be known without those values, so it is said, never guessed.
def resign_urls(data: bytes, swaps, now: float, on_host,
                left: list | None = None) -> tuple[bytes, list[tuple]]:
    import calendar
    import itertools
    import time

    done: list[tuple] = []

    def one(m: re.Match) -> bytes:
        host = m.group(1).decode("ascii").lower()
        raw = m.group(2) + m.group(3) + m.group(4)
        target = raw.replace(b"&amp;", b"&").decode("ascii")
        q = dict(parse_qsl(target.partition("?")[2], keep_blank_values=True))
        scope = q.get("X-Amz-Credential", "").split("/")
        signed = q.get("X-Amz-SignedHeaders", "").split(";")
        others = [n for n in signed if n != "host"]
        if q.get("X-Amz-Algorithm") != "AWS4-HMAC-SHA256" or len(scope) != 5 \
                or scope[4] != "aws4_request" or "host" not in signed \
                or len(others) > _URL_HEADERS or scope[3].lower() in _MINTING["sigv4"]:
            return m.group(0)
        try:
            start = calendar.timegm(time.strptime(q.get("X-Amz-Date", ""), "%Y%m%dT%H%M%SZ"))
            until = start + int(q.get("X-Amz-Expires", ""))
        except (ValueError, OverflowError):
            return m.group(0)
        if until <= now:
            return m.group(0)
        # The values of the headers beyond its host, as what the run wrote gives them.
        values = [_header_values(data, n) for n in others]
        if not all(values):
            if left is not None:
                for s in swaps:
                    if s.service.sign == "sigv4" and on_host(host, s) \
                            and scope[0] in (s.settings or {}).values():
                        missing = [n for n, v in zip(others, values) if not v]
                        if (s.account, host, missing, until) not in left:
                            left.append((s.account, host, missing, until))
                        break
            return m.group(0)
        tries = list(itertools.islice(itertools.product(*values), _URL_TRIES))
        sig = m.group(3).decode("ascii")
        for s in swaps:
            if s.service.sign != "sigv4" or not on_host(host, s):
                continue
            for method, payload, given in itertools.product(
                    _URL_METHODS, ("UNSIGNED-PAYLOAD", _EMPTY_SHA), tries):
                heads = [("host", m.group(1).decode("ascii")), *zip(others, given)]
                mine = _sigv4_signature(s.placeholder, scope, signed, method, target, heads,
                                        b"", when=q["X-Amz-Date"], payload=payload,
                                        presigned=True)
                if not hmac.compare_digest(mine, sig):
                    continue
                real = _sigv4_signature(s.value, scope, signed, method, target, heads, b"",
                                        when=q["X-Amz-Date"], payload=payload, presigned=True)
                done.append((s.account, host, method, target.partition("?")[0], until))
                return m.group(0)[:m.start(3) - m.start(0)] + real.encode() \
                    + m.group(0)[m.end(3) - m.start(0):]
        return m.group(0)

    if b"X-Amz-Signature=" not in data:
        return data, done
    return _PRESIGNED_URL.sub(one, data), done
