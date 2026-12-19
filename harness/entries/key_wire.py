# harness/entries/key_wire.py
# Purpose: Account passwords a service takes by a protocol of its own, put in here (a run on a
#   machine: harness.entries.intercept.KeyGate, Service.wire), the jail there holding only the
#   placeholder. The gate asks the run's way out for the jail's connection as it asked; then:
#   * IMAP (993 TLS, 143 STARTTLS): LOGIN's password and AUTHENTICATE PLAIN's (also as an
#     initial response), then the connection as it is;
#   * SMTP (465 TLS, 587/25 STARTTLS): AUTH PLAIN and AUTH LOGIN's password, then as it is;
#   * IRC (6697 TLS, else plain): PASS, SASL PLAIN (AUTHENTICATE) and NickServ IDENTIFY (only
#     their password parameter; a line with a CR or NUL inside ends the connection), the whole
#     session through;
#   (each of these three given its password only once the server's certificate was checked for
#   its name: over plain IMAP, SMTP or IRC the placeholder goes on as it is, and a
#   "wire_withheld" record on the gate says why);
#   * PostgreSQL: the jail's client is asked for its password in clear (over the TLS it chose,
#     ended here) and must give the placeholder; the server is then authenticated with the real
#     password by whatever it asks (SCRAM-SHA-256, MD5, clear), and the session goes on as it is
#     (with no PGSSLMODE, or prefer or allow: over TLS checked for the host whenever the server
#     takes it; one whose certificate cannot be checked reached again over TLS unchecked, and
#     there, as over no TLS, given SCRAM only, never the password in clear or as MD5);
#   * ZeroC Ice (OMERO's Glacier2 router, omero-py): Glacier2's createSession, its user and
#     password strings given the real password (a session key is both), then as it is;
#   * MySQL / MariaDB: the jail's client authenticates here (mysql_native_password with a
#     challenge of the gate's own, checked against the placeholder); the server with the real
#     password by its own plugin, over TLS checked for the host whenever the server takes TLS
#     (whatever the jail's client asked; one whose certificate cannot be checked, as MySQL 8's
#     self-signed one, reached again over TLS unchecked and given only a scramble)
#     (mysql_native_password; caching_sha2_password, its full
#     authentication and mysql_clear_password only over TLS checked for the host: never with
#     the server's RSA key, read where anyone between could give their own), then as it is.
#   TLS the jail's client uses is ended with the run's certificate for the host; the server's
#   is checked against this computer's authorities, except where the person's own setting says
#   not to (PGSSLMODE require, as libpq does) and for OMERO's Glacier2 (below).
#   A PostgreSQL or MySQL server certificate that cannot be checked for its name is taken as
#   checked only when its SHA-256 (the server's own certificate, DER) is the one the owner
#   trusted for that account at that host:port in Settings (harness.entries.accounts
#   trust_certificate; compared in constant time; that account's password alone); otherwise the
#   refusal says the fingerprint it showed and where to trust it, or that it is not the one
#   trusted. server_certificate() looks a server's certificate up for Settings.
# Used by: harness.entries.intercept (KeyGate._one), harness.ui.entry_accounts_routes
#   (server_certificate), tests/entries/test_machine_keys.py,
#   tests/entries/test_entry_accounts.py, tests/machines/test_real_vm.py.

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import os
import re
import socket
import ssl
import struct

from harness.runtime import winsock_unix

TLS_FIRST = {"imap": (993,), "smtp": (465,), "irc": (6697,)}
# The largest Ice message read whole here before its login (omero-py's Ice.MessageSizeMax is
# 250 MB; a login is a few hundred bytes).
ICE_MAX = 1 << 20


# Ice's "size": one byte below 255, else 255 and an int32.
def _ice_size(data: bytes, at: int) -> tuple[int, int]:
    if data[at] != 255:
        return data[at], at + 1
    return struct.unpack_from("<i", data, at + 1)[0], at + 5


def _ice_put_size(n: int) -> bytes:
    return bytes([n]) if n < 255 else b"\xff" + struct.pack("<i", n)


def _ice_string(data: bytes, at: int) -> tuple[bytes, int]:
    n, at = _ice_size(data, at)
    if at + n > len(data):
        raise ValueError("an Ice string past its message")
    return data[at:at + n], at + n


# Returns: Ice request message ``head`` + ``body`` (its 14-byte header, the rest) as it goes on
#   when it is Glacier2's createSession(userId, password): its two strings given ``real`` (the
#   placeholder replaced: a session key is both), the encapsulation's and the message's sizes
#   made again, sent uncompressed (a bzip2-compressed one read first); None for any other
#   message.
def ice_login(head: bytes, body: bytes, real):
    import bz2

    if head[9] == 2:
        # Compressed: its uncompressed size, then bzip2 data (of what follows the header).
        body = bz2.decompress(body[4:])
    at = 4                                              # its request id
    _name, at = _ice_string(body, at)                  # its identity: name, category
    _cat, at = _ice_string(body, at)
    facets, at = _ice_size(body, at)
    for _ in range(facets):
        _f, at = _ice_string(body, at)
    op, at = _ice_string(body, at)
    if op != b"createSession":
        return None
    at += 1                                             # its mode
    pairs, at = _ice_size(body, at)
    for _ in range(pairs * 2):
        _x, at = _ice_string(body, at)
    enc_at = at
    enc_size = struct.unpack_from("<i", body, at)[0]
    major, minor = body[at + 4], body[at + 5]
    params_at = at + 6
    user, after = _ice_string(body, params_at)
    password, after = _ice_string(body, after)
    rest = body[after:enc_at + enc_size]
    u = real(user.decode("utf-8", "replace"), "login").encode("utf-8")
    p = real(password.decode("utf-8", "replace"), "login").encode("utf-8")
    params = _ice_put_size(len(u)) + u + _ice_put_size(len(p)) + p + rest
    out = (body[:enc_at] + struct.pack("<i", len(params) + 6) + bytes([major, minor]) + params
           + body[enc_at + enc_size:])
    return head[:9] + bytes([1 if head[9] else 0]) + struct.pack("<i", len(out) + 14) + out


# Serves one of the jail's connections to ``host``:``port`` (``head``: its CONNECT) by
# ``protocol``, the passwords of ``swaps`` put in; records it on ``gate``.
def serve(gate, conn, head: bytes, host: str, port: int, protocol: str, swaps) -> None:
    from harness.entries.intercept import _splice, _take_head

    up = None
    try:
        up = winsock_unix.unix_connect(str(gate.upstream))
        up.sendall(head)
        answer = _take_head(up)
        if answer is None or not answer.startswith(b"HTTP/1.1 200"):
            conn.sendall(answer or b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        w = _Wire(gate, conn, up, host, swaps)
        # A mail or chat password goes only to a server whose certificate was checked for
        # ``host`` (TLS first, or STARTTLS taken): never in clear, to whoever answers.
        w.checked_only, w.protocol, w.port = protocol in ("imap", "smtp", "irc"), protocol, port
        w.head = head
        tls_irc = protocol == "irc" and any(
            str(s.settings.get("IRC_USE_TLS", "")).strip().lower() in ("1", "true", "yes", "on")
            for s in swaps)
        if port in TLS_FIRST.get(protocol, ()) or tls_irc:
            w.tls_both()
        getattr(w, protocol)()
        gate._record(host, protocol.upper(), f":{port}", 0, w.used)
        if protocol not in ("irc", "ice"):
            _splice(w.cli, w.srv)
    except (OSError, ValueError, ssl.SSLError, EOFError, struct.error):
        pass
    finally:
        for s in (conn, up):
            if s is not None:
                with contextlib.suppress(OSError):
                    s.close()


class _Wire:

    def __init__(self, gate, cli, srv, host: str, swaps) -> None:
        self.gate, self.cli, self.srv, self.host, self.swaps = gate, cli, srv, host, swaps
        self.used: list[tuple[str, str]] = []
        self._cbuf, self._sbuf = b"", b""
        # Whether the server's TLS certificate was checked for ``host``; whether real() puts a
        # password in only then.
        self.verified, self.checked_only = False, False
        self.protocol, self.port, self._said, self.head = "", 0, False, b""
        # When the server's certificate was taken by a fingerprint the person trusted (in place
        # of a check for its name): the accounts that trusted it, the only ones whose password
        # it is given (_checked_for); None when it was checked for its name. ``sha256``: the
        # fingerprint of the certificate a server showed that could not be checked.
        self.pinned_for: set | None = None
        self.sha256 = ""

    # -- plumbing

    def tls_client(self) -> None:
        # (tls_ready: a Winsock Unix socket on Windows, which ssl cannot wrap as it is.)
        self.cli = self.gate._server(self.host, alpn=False).wrap_socket(
            winsock_unix.tls_ready(self.cli), server_side=True)

    def tls_server(self, verify: bool = True) -> None:
        ctx = ssl.create_default_context(cafile=self.gate.UPSTREAM_CAFILE)
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        self.srv = ctx.wrap_socket(winsock_unix.tls_ready(self.srv), server_hostname=self.host)
        self.verified = verify

    def tls_both(self) -> None:
        self.tls_client()
        self.tls_server()

    # After the server's certificate failed its check for its name (``exc``) and it was reached
    # again over TLS unchecked: the certificate it showed taken as checked when its SHA-256 (of
    # its own certificate, DER) is the one an account trusted for this host:port (compared in
    # constant time; only for those accounts). Returns: what the password is given without, in
    # words (said when it is withheld): the fingerprint, and where to trust it or that it is not
    # the one trusted.
    def _pinned(self, exc: ssl.SSLCertVerificationError) -> str:
        from harness.entries.accounts import ACCOUNTS, pin_shown

        der = self.srv.getpeercert(binary_form=True) or b""
        self.sha256 = hashlib.sha256(der).hexdigest()
        where = f"{self.host}:{self.port}"
        pins = [(s.account, s.pin[1]) for s in self.swaps if s.pin and s.pin[0] == where]
        matched = {a for a, pin in pins if der and hmac.compare_digest(pin, self.sha256)}
        if matched:
            self.verified, self.pinned_for = True, matched
        names = ", ".join(sorted({ACCOUNTS[s.account].name if s.account in ACCOUNTS
                                  else s.account for s in self.swaps}))
        said = (f"its TLS certificate could not be checked for its name "
                f"({exc.verify_message or exc.reason})")
        shown = pin_shown(self.sha256)
        if pins and not matched:
            return (f"{said}, and it is not the certificate you trusted for {where}: it showed "
                    f"one of SHA-256 fingerprint {shown}, you trusted "
                    f"{', '.join(pin_shown(p) for _a, p in pins)}. Someone between could be "
                    f"answering in its place; if your server's certificate was changed, trust "
                    f"the new one in Haskap ({names}: Change, Server certificate)")
        return (f"{said}; the certificate it showed has SHA-256 fingerprint {shown}. If that "
                f"is your server's own certificate, trust it in Haskap ({names}: Change, Server "
                f"certificate)")

    # Returns: Whether ``swap``'s password may go where only TLS checked for the server's name
    #   is enough: checked for its name, or taken by the fingerprint its own account trusted.
    def _checked_for(self, swap) -> bool:
        return self.verified and (self.pinned_for is None or swap.account in self.pinned_for)

    def _line(self, side: str) -> bytes:
        buf = self._cbuf if side == "c" else self._sbuf
        sock = self.cli if side == "c" else self.srv
        while b"\n" not in buf:
            got = sock.recv(65536)
            if not got:
                raise EOFError
            buf += got
            if len(buf) > 1 << 20:
                raise ValueError("line too long")
        line, _, rest = buf.partition(b"\n")
        if side == "c":
            self._cbuf = rest
        else:
            self._sbuf = rest
        return line + b"\n"

    def _exact(self, side: str, n: int) -> bytes:
        buf = self._cbuf if side == "c" else self._sbuf
        sock = self.cli if side == "c" else self.srv
        while len(buf) < n:
            got = sock.recv(65536)
            if not got:
                raise EOFError
            buf += got
        out, rest = buf[:n], buf[n:]
        if side == "c":
            self._cbuf = rest
        else:
            self._sbuf = rest
        return out

    def _drain(self) -> None:
        # What was read ahead goes on before the connection is spliced.
        if self._cbuf:
            self.srv.sendall(self._cbuf)
            self._cbuf = b""
        if self._sbuf:
            self.cli.sendall(self._sbuf)
            self._sbuf = b""

    # Makes ``srv`` a new connection to the server, asked of the run's way out as the jail's was
    # (``head``).
    def _again(self) -> None:
        from harness.entries.intercept import _take_head

        with contextlib.suppress(OSError):
            self.srv.close()
        self.srv, self._sbuf = winsock_unix.unix_connect(str(self.gate.upstream)), b""
        self.srv.sendall(self.head)
        answer = _take_head(self.srv)
        if answer is None or not answer.startswith(b"HTTP/1.1 200"):
            raise EOFError

    # Records on the gate, once a connection, that the password of ``accounts`` was not given
    # to the server, and ``why`` (in words, said in the run's outcome): not only "authentication
    # failed".
    def withheld(self, accounts, why: str) -> None:
        if self._said:
            return
        self._said = True
        accounts = sorted(set(accounts))
        problem = (f"{', '.join(accounts)}'s password was not given to {self.host} "
                   f"({self.protocol.upper()}, port {self.port}): {why}")
        record = {"event": "adapter_control", "control": "wire_withheld", "host": self.host,
                  "method": self.protocol.upper(), "path": f":{self.port}", "status": 0,
                  "accounts": accounts, "reason": problem, "problem": problem}
        if self.sha256:
            # (The certificate it showed that could not be checked, to trust in Settings.)
            record["sha256"] = self.sha256
        with self.gate._lock:
            self.gate.records.append(record)

    def real(self, text: str, how: str) -> str:
        if self.checked_only and not self.verified:
            if mine := [s.account for s in self.swaps if s.placeholder in text]:
                self.withheld(mine, "the connection to it is not TLS checked for its name "
                              "(use its TLS port, or STARTTLS), so whoever answers there could "
                              "be anyone")
            return text
        for s in self.swaps:
            if s.placeholder in text:
                text = text.replace(s.placeholder, s.value)
                self.used.append((s.account, how))
        return text

    # Returns: ``word``, a whole password parameter, as real() gives it when it is exactly an
    #   account's placeholder; else as it is (a placeholder elsewhere in a line never put in).
    def real_word(self, word: str, how: str) -> str:
        if not any(s.placeholder == word for s in self.swaps):
            return word
        return self.real(word, how)

    def _plain(self, b64: str) -> str:
        # SASL PLAIN's authzid NUL authcid NUL password, its password put in.
        try:
            raw = base64.b64decode(b64.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return b64
        got = self.real(raw, "sasl")
        return base64.b64encode(got.encode("utf-8")).decode("ascii") if got != raw else b64

    # -- IMAP

    def imap(self) -> None:
        self.cli.sendall(self._line("s"))                 # its greeting
        while True:
            line = self._line("c")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            tag, _, rest = text.partition(" ")
            cmd = rest.split(" ", 1)[0].upper()
            arg = rest[len(cmd):].strip()
            done = False
            if cmd == "LOGIN":
                line = f"{tag} LOGIN {self.real(arg, 'login')}\r\n".encode()
                done = True
            elif cmd == "AUTHENTICATE" and arg.upper().startswith("PLAIN"):
                ir = arg[5:].strip()
                if ir:
                    line = f"{tag} AUTHENTICATE PLAIN {self._plain(ir)}\r\n".encode()
                else:
                    self.srv.sendall(line)
                    cont = self._line("s")
                    self.cli.sendall(cont)
                    if cont.startswith(b"+"):
                        line = (self._plain(self._line("c").decode()) + "\r\n").encode()
                done = True
            self.srv.sendall(line)
            starttls = cmd == "STARTTLS"
            while True:
                answer = self._line("s")
                self.cli.sendall(answer)
                if answer.startswith(tag.encode() + b" "):
                    break
            ok = answer.split(b" ")[1:2] == [b"OK"]
            if starttls and ok:
                self.tls_both()
            if done and ok:
                return self._drain()

    # -- SMTP

    def _smtp_answer(self) -> bytes:
        while True:
            line = self._line("s")
            self.cli.sendall(line)
            if line[3:4] != b"-":
                return line

    def smtp(self) -> None:
        self._smtp_answer()                               # its greeting
        while True:
            line = self._line("c")
            words = line.decode("utf-8", "replace").strip().split(" ")
            cmd = words[0].upper()
            if cmd == "AUTH" and len(words) >= 2 and words[1].upper() == "PLAIN":
                if len(words) > 2:
                    line = f"AUTH PLAIN {self._plain(words[2])}\r\n".encode()
                    self.srv.sendall(line)
                else:
                    self.srv.sendall(line)
                    if self._smtp_answer().startswith(b"334"):
                        self.srv.sendall((self._plain(self._line("c").decode()) + "\r\n")
                                         .encode())
                # (Refused, its client may try another mechanism: still read here.)
                if self._smtp_answer().startswith(b"235"):
                    return self._drain()
                continue
            if cmd == "AUTH" and len(words) >= 2 and words[1].upper() == "LOGIN":
                self.srv.sendall(line)
                while True:
                    answer = self._smtp_answer()
                    if not answer.startswith(b"334"):
                        break
                    sent = self._line("c").decode().strip()
                    try:
                        said = base64.b64decode(sent, validate=True).decode("utf-8")
                        got = self.real(said, "login")
                        sent = base64.b64encode(got.encode()).decode() if got != said else sent
                    except (binascii.Error, UnicodeDecodeError):
                        pass
                    self.srv.sendall((sent + "\r\n").encode())
                if answer.startswith(b"235"):
                    return self._drain()
                continue
            self.srv.sendall(line)
            if cmd not in ("EHLO", "HELO", "STARTTLS", "NOOP", "RSET"):
                return self._drain()
            answer = self._smtp_answer()
            if cmd == "STARTTLS" and answer.startswith(b"220"):
                self.tls_both()

    # -- Both ways in one thread (a TLS connection is never read and written from two threads
    # at once: OpenSSL's connection objects are not safe for that, and a race broke sessions).
    # ``take(buf)`` is given what the client sent so far and returns (what goes on to the
    # server, what it keeps for later); the server's bytes go to the client as they come.

    def _both_ways(self, take) -> None:
        import select

        if self._sbuf:
            self.cli.sendall(self._sbuf)
            self._sbuf = b""
        if self._cbuf:
            out, self._cbuf = take(self._cbuf)
            if out:
                self.srv.sendall(out)
        open_c, open_s = True, True
        try:
            while open_c or open_s:
                socks = [x for x, o in ((self.cli, open_c), (self.srv, open_s)) if o]
                ready = [x for x in socks if getattr(x, "pending", lambda: 0)()]
                if not ready:
                    ready, _, _ = select.select(socks, [], [], 600)
                    if not ready:
                        return
                for x in ready:
                    # (Not waiting in a read: readable may be a TLS record with no data in it,
                    # a TLS 1.3 session ticket, while the other side waits on this one.)
                    x.settimeout(0)
                    try:
                        data = x.recv(65536)
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                        continue
                    finally:
                        x.settimeout(None)
                    if x is self.cli:
                        if not data:
                            open_c = False
                            if self._cbuf:
                                self.srv.sendall(self._cbuf)
                                self._cbuf = b""
                            with contextlib.suppress(OSError):
                                self.srv.shutdown(socket.SHUT_WR)
                            continue
                        out, self._cbuf = take(self._cbuf + data)
                        if len(self._cbuf) > 1 << 20:
                            raise ValueError("a client message too long")
                        if out:
                            self.srv.sendall(out)
                    else:
                        if not data:
                            open_s = False
                            with contextlib.suppress(OSError):
                                self.cli.shutdown(socket.SHUT_WR)
                            continue
                        self.cli.sendall(data)
        except (EOFError, OSError, ValueError):
            pass

    # -- IRC: the whole session, its client's lines read here.

    def irc(self) -> None:
        def take(buf: bytes) -> tuple[bytes, bytes]:
            out = b""
            while b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                text = line.decode("utf-8", "replace").removesuffix("\r")
                # (A CR or NUL inside a line: many servers end a line there, so what follows
                # would be a line of the jail's own, after any password put in before it.)
                if "\r" in text or "\0" in text:
                    raise ValueError("a CR or NUL inside an IRC line")
                cmd = text.split(" ", 1)[0].upper()
                # Only the password parameter itself is given the password: PASS's one, and
                # IDENTIFY's last.
                if cmd == "PASS":
                    head, sep, word = text.partition(" ")
                    colon = ":" if word.startswith(":") else ""
                    text = head + sep + colon + self.real_word(word[len(colon):], "pass")
                elif cmd == "AUTHENTICATE" and text[13:].strip() not in ("PLAIN", "+", "*"):
                    text = "AUTHENTICATE " + self._plain(text[13:])
                elif m := re.match(r"(?i)^(PRIVMSG\s+NickServ\s+:\s*IDENTIFY|NICKSERV\s+IDENTIFY|"
                                   r"NS\s+IDENTIFY)\s", text):
                    head, sep, word = text.rpartition(" ")
                    if len(head) >= m.end() - 1:
                        colon = ":" if word.startswith(":") else ""
                        text = head + sep + colon + self.real_word(word[len(colon):], "identify")
                out += (text + "\r\n").encode("utf-8")
            return out, buf

        self._both_ways(take)

    # -- ZeroC Ice (OMERO's Glacier2 router): TLS first on any port (omero-py's router is
    # always "ssl"), the server's certificate taken unchecked as omero-py's own client takes it
    # (IceSSL.VerifyPeer=0, omero/clients.py); each request message the client sends read until
    # its Glacier2 createSession(userId, password), whose two strings get the real password (a
    # session key is both, joinSession), then the rest as it is.

    def ice(self) -> None:
        self.tls_client()
        self.tls_server(verify=False)
        done = [False]

        def take(buf: bytes) -> tuple[bytes, bytes]:
            out = b""
            while not done[0] and len(buf) >= 14:
                if buf[:4] != b"IceP":
                    raise ValueError("not an Ice message")
                size = struct.unpack("<i", buf[10:14])[0]
                if not 14 <= size <= ICE_MAX:
                    raise ValueError("an Ice message of an unexpected size")
                if len(buf) < size:
                    break
                head, body, buf = buf[:14], buf[14:size], buf[size:]
                got = ice_login(head, body, self.real) if head[8] == 0 else None
                out += got if got is not None else head + body
                done[0] = got is not None
            if done[0]:
                out, buf = out + buf, b""
            return out, buf

        self._both_ways(take)

    # -- PostgreSQL

    def _pg_msg(self, side: str) -> tuple[bytes, bytes]:
        kind = self._exact(side, 1)
        n = struct.unpack("!I", self._exact(side, 4))[0]
        return kind, self._exact(side, n - 4)

    def _pg_err(self, why: str) -> None:
        fields = b"SFATAL\0VFATAL\0C28P01\0M" + why.encode() + b"\0\0"
        self.cli.sendall(b"E" + struct.pack("!I", len(fields) + 4) + fields)

    def postgres(self) -> None:
        n = struct.unpack("!I", self._exact("c", 4))[0]
        body = self._exact("c", n - 4)
        code = struct.unpack("!I", body[:4])[0]
        if code == 80877104:                                # GSSENCRequest: no
            self.cli.sendall(b"N")
            n = struct.unpack("!I", self._exact("c", 4))[0]
            body = self._exact("c", n - 4)
            code = struct.unpack("!I", body[:4])[0]
        tls = code == 80877103
        if tls:                                             # SSLRequest: ended here
            self.cli.sendall(b"S")
            self.tls_client()
            n = struct.unpack("!I", self._exact("c", 4))[0]
            body = self._exact("c", n - 4)
            code = struct.unpack("!I", body[:4])[0]
        mode = next((s.settings.get("PGSSLMODE", "") for s in self.swaps), "") or "prefer"
        # (No mode the person chose, or prefer or allow: TLS checked for the host whenever the
        # server takes it; one whose certificate cannot be checked reached again over TLS
        # unchecked, and then given only SCRAM, never the password in clear or as MD5.)
        loose = mode in ("prefer", "allow")
        unchecked = "it was reached without TLS"
        if tls or mode not in ("disable", "allow"):
            self.srv.sendall(struct.pack("!II", 8, 80877103))
            if self._exact("s", 1) == b"S":
                try:
                    self.tls_server(verify=loose or mode in ("verify-ca", "verify-full"))
                except ssl.SSLCertVerificationError as exc:
                    if not loose:
                        raise
                    self._again()
                    self.srv.sendall(struct.pack("!II", 8, 80877103))
                    if self._exact("s", 1) != b"S":
                        raise EOFError from None
                    self.tls_server(verify=False)
                    # (Taken as checked when its certificate is the one trusted here.)
                    unchecked = self._pinned(exc)
            elif mode in ("require", "verify-ca", "verify-full"):
                return self._pg_err("the server does not take TLS")
            else:
                unchecked = "the server does not take TLS"
        if code == 80877102:                                # CancelRequest: as it is
            self.srv.sendall(struct.pack("!I", n) + body)
            raise EOFError
        params = body[4:].split(b"\0")
        user = next((params[i + 1].decode() for i in range(0, len(params) - 1, 2)
                     if params[i] == b"user"), "")
        # The jail's client gives its password here (the placeholder), in clear, inside the TLS
        # it chose.
        self.cli.sendall(b"R" + struct.pack("!II", 8, 3))
        kind, pw = self._pg_msg("c")
        given = pw.rstrip(b"\0").decode("utf-8", "replace")
        swap = next((s for s in self.swaps if s.placeholder == given), None)
        if kind != b"p" or swap is None:
            return self._pg_err(f'password authentication failed for user "{user}"')
        self.srv.sendall(struct.pack("!I", n) + body)
        real = swap.value
        scram = None
        while True:
            kind, msg = self._pg_msg("s")
            if kind == b"E":
                self.cli.sendall(kind + struct.pack("!I", len(msg) + 4) + msg)
                raise EOFError
            if kind != b"R":
                raise ValueError("unexpected message during authentication")
            sub = struct.unpack("!I", msg[:4])[0]
            if sub == 0:
                self.used.append((swap.account, "password"))
                self.cli.sendall(b"R" + struct.pack("!II", 8, 0))
                return self._drain()
            if sub in (3, 5) and loose and not self._checked_for(swap):
                how = "in clear" if sub == 3 else "as MD5"
                why = (f"it asks for the password {how}, which Haskap gives only over TLS "
                       f"checked for its name, or by SCRAM ({unchecked})")
                self.withheld([swap.account], why)
                return self._pg_err("Haskap did not log in: " + why)
            if sub == 3:
                out = real.encode() + b"\0"
                self.srv.sendall(b"p" + struct.pack("!I", len(out) + 4) + out)
            elif sub == 5:
                inner = hashlib.md5((real + user).encode()).hexdigest()
                out = b"md5" + hashlib.md5(inner.encode() + msg[4:8]).hexdigest().encode() + b"\0"
                self.srv.sendall(b"p" + struct.pack("!I", len(out) + 4) + out)
            elif sub == 10:
                mechs = msg[4:].split(b"\0")
                if b"SCRAM-SHA-256" not in mechs:
                    return self._pg_err("the server asks only for SCRAM with channel binding")
                scram = _Scram(real)
                first = scram.first().encode()
                out = b"SCRAM-SHA-256\0" + struct.pack("!i", len(first)) + first
                self.srv.sendall(b"p" + struct.pack("!I", len(out) + 4) + out)
            elif sub == 11 and scram is not None:
                out = scram.final(msg[4:].decode()).encode()
                self.srv.sendall(b"p" + struct.pack("!I", len(out) + 4) + out)
            elif sub == 12 and scram is not None:
                if not scram.check(msg[4:].decode()):
                    return self._pg_err("the server's SCRAM signature is wrong")
            else:
                return self._pg_err("the server asks for an authentication Haskap cannot give")

    # -- MySQL / MariaDB

    def _my_packet(self, side: str) -> tuple[int, bytes]:
        head = self._exact(side, 4)
        n = head[0] | head[1] << 8 | head[2] << 16
        return head[3], self._exact(side, n)

    def _my_send(self, side: str, seq: int, payload: bytes) -> None:
        sock = self.cli if side == "c" else self.srv
        n = len(payload)
        sock.sendall(bytes([n & 255, n >> 8 & 255, n >> 16 & 255, seq & 255]) + payload)

    # Returns: The server's handshake packet (its sequence number, its payload) on a new
    #   connection to it (_again).
    def _my_again(self) -> tuple[int, bytes]:
        self._again()
        seq, hs = self._my_packet("s")
        if hs[:1] == b"\xff":
            raise EOFError
        return seq, hs

    # Answers the jail's client with an access-denied error saying ``why``; ends the connection.
    def _my_err(self, seq: int, why: bytes) -> None:
        self._my_send("c", seq, b"\xff" + struct.pack("<H", 1045) + b"#28000" + why)
        raise EOFError

    def mysql(self) -> None:
        ssl_flag, compress, plugin_auth, secure = 0x800, 0x20, 0x80000, 0x8000
        seq, hs = self._my_packet("s")
        if hs[:1] == b"\xff":
            self._my_send("c", seq, hs)
            raise EOFError
        v_end, server_salt, server_plugin, server_caps, charset, status = _my_hello(hs)
        # The jail's client: a challenge of the gate's own, mysql_native_password, the server's
        # capabilities but compression (and TLS, ended here).
        mine = os.urandom(20).translate(bytes(range(1, 128)) * 2 + bytes(2))
        caps = (server_caps | ssl_flag | plugin_auth | secure) & ~compress
        out = (hs[:v_end + 1] + hs[v_end + 1:v_end + 5] + mine[:8] + b"\0"
               + struct.pack("<H", caps & 0xFFFF) + bytes([charset]) + status
               + struct.pack("<H", caps >> 16) + bytes([21]) + bytes(10) + mine[8:] + b"\0"
               + b"mysql_native_password\0")
        self._my_send("c", 0, out)
        cseq, resp = self._my_packet("c")
        client_caps = struct.unpack("<I", resp[:4])[0]
        tls = bool(client_caps & ssl_flag) and len(resp) == 32
        if tls:
            self.tls_client()
            cseq, resp = self._my_packet("c")
            client_caps = struct.unpack("<I", resp[:4])[0]
        k = 32
        user_end = resp.index(b"\0", k)
        user = resp[k:user_end]
        k = user_end + 1
        if client_caps & 0x200000:                          # lenenc auth data
            alen2, k = _lenenc(resp, k)
        elif client_caps & secure:
            alen2, k = resp[k], k + 1
        else:
            alen2 = resp.index(b"\0", k) - k
        auth = resp[k:k + alen2]
        k += alen2 + (0 if client_caps & secure else 1)
        rest = resp[k:]
        db = b""
        if client_caps & 0x8:                                # CONNECT_WITH_DB
            db, rest = rest.split(b"\0", 1)
        client_plugin = ""
        if client_caps & plugin_auth and rest:
            client_plugin, _, rest = rest.partition(b"\0")
            client_plugin = client_plugin.decode()
        attrs = rest
        if client_plugin and client_plugin != "mysql_native_password":
            cseq += 1
            self._my_send("c", cseq, b"\xfemysql_native_password\0" + mine + b"\0")
            cseq, auth = self._my_packet("c")
        swap = next((s for s in self.swaps if hmac.compare_digest(
            _native(s.placeholder, mine), auth)), None)
        if swap is None:
            return self._my_err(cseq + 1, b"Access denied for user '" + user + b"'")
        real = swap.value
        # The server: TLS checked for its name whenever it takes TLS, whatever the jail's client
        # asked (its side is a local socket), so its full authentication can be given over it.
        # A certificate that cannot be checked (MySQL 8's own, self-signed, by default): the
        # server reached again over TLS unchecked, given only a scramble of the password
        # (mysql_native_password, caching_sha2_password's fast authentication), never more.
        sseq = seq + 1
        caps_up = (client_caps & server_caps & ~compress) | plugin_auth | secure
        unchecked = "the server does not take TLS"
        if server_caps & ssl_flag:
            caps_up |= ssl_flag
            self._my_send("s", sseq, struct.pack("<I", caps_up) + resp[4:32])
            sseq += 1
            try:
                self.tls_server()
            except ssl.SSLCertVerificationError as exc:
                seq, hs = self._my_again()
                _v, server_salt, server_plugin, _c, _cs, _st = _my_hello(hs)
                self._my_send("s", seq + 1, struct.pack("<I", caps_up) + resp[4:32])
                sseq = seq + 2
                self.tls_server(verify=False)
                # (Taken as checked when its certificate is the one trusted here.)
                unchecked = self._pinned(exc)
        else:
            caps_up &= ~ssl_flag
        token = _scramble(server_plugin, real, server_salt)
        payload = (struct.pack("<I", caps_up) + resp[4:32] + user + b"\0"
                   + bytes([len(token)]) + token
                   + ((db + b"\0") if caps_up & 0x8 else b"")
                   + server_plugin.encode() + b"\0"
                   + (attrs if caps_up & 0x100000 else b""))
        self._my_send("s", sseq, payload)
        plugin, salt = server_plugin, server_salt
        while True:
            sseq, pkt = self._my_packet("s")
            if pkt[:1] == b"\x00":
                self.used.append((swap.account, "password"))
                self._my_send("c", cseq + 1, pkt)
                return self._drain()
            if pkt[:1] == b"\xff":
                self._my_send("c", cseq + 1, pkt)
                raise EOFError
            if pkt[:1] == b"\xfe":                          # AuthSwitchRequest
                plugin, _, salt = pkt[1:].partition(b"\0")
                plugin, salt = plugin.decode(), salt.rstrip(b"\0")
                if plugin == "mysql_clear_password":
                    if not self._checked_for(swap):
                        why = ("it asks for the password in clear (mysql_clear_password), "
                               f"which Haskap sends only over TLS checked for its name "
                               f"({unchecked})")
                        self.withheld([swap.account], why)
                        return self._my_err(cseq + 1, b"Haskap did not log in: " + why.encode())
                    out = real.encode() + b"\0"
                else:
                    out = _scramble(plugin, real, salt)
                self._my_send("s", sseq + 1, out)
            elif pkt[:1] == b"\x01" and plugin == "caching_sha2_password":
                if pkt[1:2] == b"\x03":                    # fast authentication: OK follows
                    continue
                if pkt[1:2] == b"\x04":                    # full authentication
                    # (Not with the server's RSA key read without TLS checked: anyone between
                    # could give their own.)
                    if not self._checked_for(swap):
                        why = ("it asks for caching_sha2_password's full authentication, "
                               f"which Haskap gives only over TLS checked for its name "
                               f"({unchecked})")
                        self.withheld([swap.account], why)
                        return self._my_err(cseq + 1, b"Haskap did not log in: " + why.encode())
                    self._my_send("s", sseq + 1, real.encode() + b"\0")
                else:
                    raise ValueError("unexpected caching_sha2_password step")
            else:
                raise ValueError("unexpected packet during authentication")


# Returns: MySQL server handshake ``hs``'s (end of its version, salt, plugin, capabilities,
#   charset, status).
def _my_hello(hs: bytes) -> tuple[int, bytes, str, int, int, bytes]:
    v_end = hs.index(b"\0", 1)
    i = v_end + 1 + 4
    salt1 = hs[i:i + 8]
    i += 9
    cap_lo = struct.unpack("<H", hs[i:i + 2])[0]
    charset, status = hs[i + 2], hs[i + 3:i + 5]
    cap_hi = struct.unpack("<H", hs[i + 5:i + 7])[0]
    alen = hs[i + 7]
    j = i + 8 + 10
    salt2 = hs[j:j + max(13, alen - 8)].rstrip(b"\0")
    j += max(13, alen - 8)
    plugin = hs[j:].split(b"\0")[0].decode() or "mysql_native_password"
    return v_end, salt1 + salt2, plugin, cap_lo | cap_hi << 16, charset, status


def _lenenc(data: bytes, i: int) -> tuple[int, int]:
    b = data[i]
    if b < 0xFB:
        return b, i + 1
    size = {0xFC: 2, 0xFD: 3, 0xFE: 8}[b]
    return int.from_bytes(data[i + 1:i + 1 + size], "little"), i + 1 + size


# Returns: mysql_native_password's answer for ``password`` to challenge ``salt``.
def _native(password: str, salt: bytes) -> bytes:
    if not password:
        return b""
    p1 = hashlib.sha1(password.encode()).digest()
    p2 = hashlib.sha1(p1).digest()
    p3 = hashlib.sha1(salt[:20] + p2).digest()
    return bytes(a ^ b for a, b in zip(p1, p3, strict=True))


# Returns: ``plugin``'s answer for ``password`` to challenge ``salt``.
def _scramble(plugin: str, password: str, salt: bytes) -> bytes:
    if plugin == "caching_sha2_password":
        p1 = hashlib.sha256(password.encode()).digest()
        p2 = hashlib.sha256(hashlib.sha256(p1).digest() + salt[:20]).digest()
        return bytes(a ^ b for a, b in zip(p1, p2, strict=True))
    return _native(password, salt)


# SCRAM-SHA-256 (RFC 5802, 7677) as PostgreSQL's client, without channel binding.
class _Scram:

    def __init__(self, password: str) -> None:
        self.password = password
        self.nonce = base64.b64encode(os.urandom(18)).decode()
        self.bare = f"n=,r={self.nonce}"
        self.signature = b""

    def first(self) -> str:
        return "n,," + self.bare

    def final(self, server_first: str) -> str:
        parts = dict(p.split("=", 1) for p in server_first.split(","))
        if not parts["r"].startswith(self.nonce):
            raise ValueError("SCRAM nonce mismatch")
        salted = hashlib.pbkdf2_hmac("sha256", self.password.encode(), base64.b64decode(parts["s"]),
                                     int(parts["i"]))
        client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
        stored = hashlib.sha256(client_key).digest()
        without = f"c=biws,r={parts['r']}"
        auth = f"{self.bare},{server_first},{without}".encode()
        proof = bytes(a ^ b for a, b in zip(client_key, hmac.new(stored, auth, hashlib.sha256)
                                            .digest(), strict=True))
        server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
        self.signature = hmac.new(server_key, auth, hashlib.sha256).digest()
        return f"{without},p={base64.b64encode(proof).decode()}"

    def check(self, server_final: str) -> bool:
        got = dict(p.split("=", 1) for p in server_final.split(",") if "=" in p)
        return hmac.compare_digest(base64.b64decode(got.get("v", "")), self.signature)


# Returns: The certificate the PostgreSQL or MySQL server (``protocol``) at ``host``:``port``
#   shows when this computer starts TLS with it as the key gate does (PostgreSQL's SSLRequest;
#   MySQL's handshake, then its SSL request), for the person to compare and trust in Settings
#   (harness.ui.entry_accounts_routes): {"sha256" (of its own certificate, DER, 64 hex digits),
#   "checked" (it is checked for its name against this computer's authorities, ``cafile``: then
#   there is nothing to trust), "subject", "issuer", "not_after" (ISO date)}. Nothing is sent
#   but the start of TLS; no password, no login.
# Errors: NoTLS when the server does not take TLS; OSError, ssl.SSLError, ValueError when it
#   cannot be reached or does not answer as its protocol does.
def server_certificate(protocol: str, host: str, port: int, cafile=None,
                       timeout: float = 10.0) -> dict:
    from cryptography import x509

    def exact(sock, n: int) -> bytes:
        out = b""
        while len(out) < n:
            got = sock.recv(n - len(out))
            if not got:
                raise EOFError
            out += got
        return out

    def start():
        sock = socket.create_connection((host, port), timeout=timeout)
        try:
            if protocol == "postgres":
                sock.sendall(struct.pack("!II", 8, 80877103))
                if exact(sock, 1) != b"S":
                    raise NoTLS
            elif protocol == "mysql":
                head = exact(sock, 4)
                hs = exact(sock, head[0] | head[1] << 8 | head[2] << 16)
                if hs[:1] == b"\xff":
                    raise ValueError("the server refused the connection")
                _v, _salt, _plugin, caps, charset, _status = _my_hello(hs)
                if not caps & 0x800:
                    raise NoTLS
                # Its SSL request: protocol 4.1, SSL, secure connection, plugin auth.
                req = (struct.pack("<I", 0x200 | 0x800 | 0x8000 | 0x80000)
                       + struct.pack("<I", 1 << 24) + bytes([charset]) + bytes(23))
                sock.sendall(bytes([len(req), 0, 0, 1]) + req)
            else:
                raise ValueError(f"no certificate to look up for {protocol}")
        except BaseException:
            sock.close()
            raise
        return sock

    der, checked = b"", False
    for verify in (True, False):
        ctx = ssl.create_default_context(cafile=cafile)
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        sock = start()
        try:
            t = ctx.wrap_socket(sock, server_hostname=host)
        except ssl.SSLCertVerificationError:
            sock.close()
            continue
        try:
            der, checked = t.getpeercert(binary_form=True) or b"", verify
        finally:
            t.close()
        break
    if not der:
        raise ValueError("the server showed no certificate")
    cert = x509.load_der_x509_certificate(der)
    return {"sha256": hashlib.sha256(der).hexdigest(), "checked": checked,
            "subject": cert.subject.rfc4514_string(), "issuer": cert.issuer.rfc4514_string(),
            "not_after": cert.not_valid_after_utc.date().isoformat()}


# The server does not take TLS: it has no certificate to trust.
class NoTLS(ValueError):
    pass
