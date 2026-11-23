# harness/access/passwords.py
# Purpose: Checks the owner's password for strength, and hashes and verifies it.
# Used by: harness.ui.server, harness.access.login, harness.access.web, harness.ui.setup_routes.
#
# Hashes with the standard library's scrypt (hashlib.scrypt, OpenSSL's
# implementation) at N=2**17, r=8, p=1, the scrypt parameters in OWASP's
# password storage guidance (128 MiB of memory per hash). The stored form names
# its parameters, so a later version can raise them and still verify an older
# hash (needs_rehash says when to store it again):
#
#     scrypt$<log2 N>$<r>$<p>$<salt, base64>$<hash, base64>
#
# This module never writes, logs or returns the password itself. Callers store
# only the hash string (in the owner record).

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

LOG_N, R, P = 17, 8, 1
SALT_BYTES, HASH_BYTES = 16, 32
_MAXMEM = 256 * 1024 * 1024
MIN_LENGTH = 12
MAX_LENGTH = 512
# The N a stored hash may name (log2), so a damaged file cannot ask for
# gigabytes. hashlib also refuses parameters needing more than _MAXMEM
# (``_fits``): a stored hash naming them is unusable, as a malformed one is.
_LOG_N_RANGE = range(14, 21)


# Returns: True when scrypt with these parameters needs no more than _MAXMEM
#   bytes (OpenSSL's measure: 128 * r * (N + p + 2)).
def _fits(log_n: int, r: int, p: int) -> bool:
    return 128 * r * (2 ** log_n + p + 2) <= _MAXMEM


# A password that cannot be used. The message says why and never contains the
# password.
class PasswordError(ValueError):
    pass


# Lists what is wrong with a proposed owner password.
# Inputs: email, when given, rejects a password that contains its local part
#   (4 or more characters).
# Returns: Sentences for the page, length problems first; an empty list when
#   the password can be used.
def problems(password: str, *, email: str = "") -> list[str]:
    pw = password or ""
    out = []
    if len(pw) < MIN_LENGTH:
        out.append(f"Use at least {MIN_LENGTH} characters.")
    if len(pw) > MAX_LENGTH:
        out.append(f"Use at most {MAX_LENGTH} characters.")
    if pw and len(set(pw)) < 5:
        out.append("Use more different characters: this one repeats too few.")
    low = pw.lower()
    local = (email or "").split("@", 1)[0].lower()
    if pw and local and len(local) >= 4 and local in low:
        out.append("Do not build it from your email address.")
    if pw and (low.isdigit() or low in _COMMON or any(low.startswith(c) for c in _COMMON_STEMS)):
        out.append("Choose something less common.")
    return out


_COMMON = frozenset({"password1234", "123456789012", "qwertyuiopas", "letmein12345",
                     "passwordpassword", "iloveyou1234", "administrator"})
_COMMON_STEMS = ("password", "passw0rd", "qwerty", "123456", "haskap", "letmein", "admin")


# Rejects a password that problems() finds fault with.
# Errors: Raises PasswordError with every problems() sentence joined.
def check(password: str, *, email: str = "") -> None:
    found = problems(password, email=email)
    if found:
        raise PasswordError(" ".join(found))


# Unpadded base64 text of data.
def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode().rstrip("=")


# Decodes unpadded base64 text.
# Errors: binascii.Error (a ValueError) through base64 for malformed text.
def _unb64(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4))


# Derives a HASH_BYTES scrypt hash, capped at _MAXMEM.
# Errors: ValueError through hashlib when the parameters need more memory.
def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** log_n, r=r, p=p,
                          maxmem=_MAXMEM, dklen=HASH_BYTES)


# Hashes a password with a new random salt at this version's parameters.
# Returns: The stored form ("scrypt$...", see the top of this file).
# Errors: Raises PasswordError when the password is empty or longer than
#   MAX_LENGTH. Does not apply the strength rules (see check()).
def hash_password(password: str) -> str:
    if not password or len(password) > MAX_LENGTH:
        raise PasswordError("A password is 1 to 512 characters.")
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, LOG_N, R, P)
    return f"scrypt${LOG_N}${R}${P}${_b64(salt)}${_b64(digest)}"


# Splits a stored hash into its parts.
# Returns: (log2 N, r, p, salt, hash), or None when it is not a well-formed
#   scrypt hash with log2 N in _LOG_N_RANGE, r in 1..32, p in 1..4 and a memory
#   need within _MAXMEM.
def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    try:
        kind, log_n, r, p, salt, digest = (stored or "").split("$")
        if kind != "scrypt" or int(log_n) not in _LOG_N_RANGE or not 1 <= int(r) <= 32 \
                or not 1 <= int(p) <= 4 or not _fits(int(log_n), int(r), int(p)):
            return None
        return int(log_n), int(r), int(p), _unb64(salt), _unb64(digest)
    except (ValueError, TypeError):
        return None


# Verified against when no owner password exists, so that a sign-in for an
# address that is not the owner's takes as long as one that is.
_DUMMY = None


# Returns: The dummy hash, made once per process on first use.
# Side effects: Sets the module global _DUMMY.
def _dummy() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(16))
    return _DUMMY


# Checks a password against a stored hash.
# Returns: True only when the password hashes to the stored digest (compared
#   with hmac.compare_digest). False for an empty or over-long password or an
#   unparsable stored hash; those cases still compute one hash at this
#   version's parameters, so they take about as long as a real check. Also False
#   (never an error) for a password that is not UTF-8 text.
def verify(password: str, stored: str) -> bool:
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:      # a lone surrogate: no password can be this
        password = ""
    parsed = _parse(stored)
    if parsed is None or not password or len(password) > MAX_LENGTH:
        _scrypt(password[:MAX_LENGTH] if password else "x", b"\0" * SALT_BYTES, LOG_N, R, P)
        return False
    log_n, r, p, salt, digest = parsed
    return hmac.compare_digest(_scrypt(password, salt, log_n, r, p), digest)


# Spends the time of one verification against the dummy hash, for a sign-in
# with no owner password to check, so response time does not reveal that.
def burn(password: str = "") -> None:
    verify(password or "x", _dummy())


# Returns: True when the stored hash names other parameters than this
#   version's, or cannot be parsed, so it should be stored again.
def needs_rehash(stored: str) -> bool:
    parsed = _parse(stored)
    return parsed is None or parsed[:3] != (LOG_N, R, P)
