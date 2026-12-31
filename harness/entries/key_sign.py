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

import hashlib
import re

from harness.platform import native

# What reads and makes the signatures (harness/platform/shared/native/src/entries/key_sign.rs).
_RULES = native.part("key_sign")

_SIGV4 = re.compile(_RULES.SIGV4_PATTERN)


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
    return _RULES.resign(swaps, method, target, target_after, before, after, body_before,
                         body_after, used, digest, host=host)


# The credential-scope services, by signature form, whose requests make credentials of their own
# (a session token, an access key, a role's or a federated user's keys): never signed again
# here, whatever the account (the jail would be given keys that no placeholder stands for).
_MINTING = _RULES.MINTING
# The SigV4 and TC3 signatures of a request, and SigV4's signing key of a secret for a scope.
_sigv4_signature, _tc3_signature = _RULES.sigv4_signature, _RULES.tc3_signature
_sigv4_key = _RULES.sigv4_key


_STREAMING = _RULES.STREAMING
_CHUNK = re.compile(rb"([0-9a-fA-F]+);chunk-signature=([0-9a-f]{64})\r\n")


# Returns: An aws-chunked body (x-amz-content-sha256 STREAMING-AWS4-HMAC-SHA256-PAYLOAD, or its
#   -TRAILER form) with each chunk's signature (and the trailer's) made again with ``secret``,
#   chained from the request's own signature ``seed`` as AWS documents it (S3's "Transferring
#   payload in multiple chunks"); None when it is not such a body.
def aws_chunked(body: bytes, secret: str, scope: list[str], when: str, seed: str):
    return _RULES.aws_chunked(body, secret, scope, when, seed)


# Returns: What follows an aws-chunked body's last chunk (``rest``: its trailing headers, a
#   checksum, and their signature, or the closing CRLF alone) with the trailer's signature made
#   again with signing key ``key``, chained from the last chunk's signature ``prev``.
def _trailer(rest: bytes, key: bytes, where: str, when: str, prev: str) -> bytes:
    return _RULES.trailer(rest, key, (when, where), prev)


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
        prev = _RULES.chunk_signature("PAYLOAD", key, (when, where), prev, digest)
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
    return _RULES.presigned(swaps, method, target, target_after, before, after, body, used,
                            digest, host=host)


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
    return _RULES.sharedkey_strings(method, target, headers, account)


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


# Returns: (``data`` with each SigV4 presigned URL in it that the jail signed with a placeholder
#   of ``swaps`` signed again with the real secret, the same URL otherwise, each byte elsewhere
#   unchanged; what was signed: [(account, host, method, path, valid until: a Unix time)]).
#   Only a URL whose placeholder signature checks out (for one method of GET, HEAD, PUT, POST
#   and DELETE, its signed
#   headers its host, and any others (at most 6) with values what the run wrote
#   gives them (the one the jail signed checks out, so the URL is signed again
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
    return _RULES.resign_urls(data, swaps, now, on_host, left)
