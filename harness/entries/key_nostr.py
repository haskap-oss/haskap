# harness/entries/key_nostr.py
# Purpose: A Nostr private key on a machine (harness.entries.intercept.KeyGate): an account whose
#   key signs each Nostr event itself (Buzz, Hermes Agent's Nostr relay platform: secp256k1
#   BIP-340 Schnorr signatures, NIP-01 events) never sends the key, so the jail there holds a
#   placeholder private key of the same encoding (64 hex digits or a bech32 "nsec"), and here
#   each event it signed with it is signed again with the real key: its pubkey (and every
#   mention of the placeholder's pubkey in its tags and content) becomes the real key's, its
#   id is computed again (NIP-01) and its signature made again (BIP-340). Only an event whose
#   id and signature check out against the placeholder (the jail's own) is signed again; any
#   other is passed as it is, as is an event of a kind not signed again where it goes (is_bound there;
#   a NIP-42 AUTH only for the relay the connection is to, a NIP-98 HTTP auth only in the
#   Authorization header of the request it names). Where it goes:
#   * a websocket message to the account's relay (["AUTH", event]: NIP-42; ["EVENT", event]),
#     and the relay's ["OK", id, ...] answer told the id the jail made (so its client sees its
#     own event accepted);
#   * an HTTP request's NIP-98 "Authorization: Nostr <base64 event>" and a JSON body that is an
#     event, or a list holding events.
#   BIP-340 itself is in Haskap's own library (harness/platform/shared/native/src/entries/
#   key_nostr.rs, with all else here): sign, verify, x-only public keys; checked against BIP-340's published test vectors
#   (tests/entries/test_machine_keys.py).
# Used by: harness.entries.intercept (plan's stand-in, KeyGate's websocket relay),
#   harness.entries.key_sign (resign), tests/entries/test_machine_keys.py.

from __future__ import annotations

from harness.platform import native

_RULES = native.part("key_nostr")

# The x-only public key (32 bytes) of a secret; BIP-340's signature of a 32-byte message by a
# secret (``aux``: its 32 random bytes); whether a signature of a message is a public key's.
public_key, sign, verify = _RULES.public_key, _RULES.sign, _RULES.verify
# The secret a text holds (64 hex digits, or a bech32 "nsec"; None for no key), a private key made
# now in the encoding of a real one (its placeholder; None when it is no key), 32 bytes as "nsec".
secret, placeholder, _nsec = _RULES.secret, _RULES.placeholder, _RULES.nsec
# NIP-01's id of an event.
event_id = _RULES.event_id


# Returns: A websocket text message from the jail to the relay (on host ``host``) with each
#   event it signed with a placeholder (["AUTH", event] for that relay, ["EVENT", event])
#   signed again; else as it was. ``ids`` is told {real id: the id the jail made}.
def client_message(payload: bytes, swaps, used, ids: dict, host: str = "") -> bytes:
    return _RULES.client_message(payload, swaps, used, ids, host)


# Returns: A websocket text message from the relay with the id of an event signed again here
#   in its ["OK", id, ...] answer told as the jail made it; else as it was.
def server_message(payload: bytes, ids: dict) -> bytes:
    return _RULES.server_message(payload, ids)


# Returns: An HTTP header's value with a NIP-98 "Nostr <base64 event>" signed again when it is
#   for this request (``url``, ``method``); else as it was.
def header(value: str, swaps, used, url: str = "", method: str = "") -> str:
    return _RULES.header(value, swaps, used, url, method)


# Returns: A JSON request body that is an event (or a list holding events) with each the jail
#   signed signed again; else as it was.
def body(data: bytes, swaps, used) -> bytes:
    return _RULES.body(data, swaps, used)
