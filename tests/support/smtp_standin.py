# tests/support/smtp_standin.py
# Purpose: A small SMTP server on 127.0.0.1, standing in for a mail service in the tests.
# Used by: tests/support/owner_auth_world.py, tests/access/test_owner_auth_enrollment.py,
#   tests/access/test_owner_auth_gmail.py, tests/access/test_owner_auth_secrets.py,
#   tests/access/test_owner_auth_signin.py, tests/access/test_mail_repair_saves_after_send.py,
#   tests/installation/test_exec_hosts.py.
# It speaks EHLO, AUTH PLAIN, MAIL, RCPT, DATA and QUIT, with one username and password it accepts.
# `messages` holds what it received; `refuse_auth` and `refuse_recipients` make it answer as a
# service does when the credential is wrong or an address is not accepted. Nothing leaves this
# computer.
#     smtp = SMTPStandin()
#     config.configure_mail(sender="haskap@example.org", host="127.0.0.1", port=smtp.port,
#                           security="none", username=smtp.username, password=smtp.password)
#     ...
#     smtp.code_for("owner@example.org")      # the last code sent there
# It answers a refused login as Gmail does: `535-5.7.8 Username and Password not accepted` for a
# wrong credential, and `534-5.7.9 Application-specific password required` for a password in
# `needs_app_password` (an account's normal password, where Google takes only an app password).
# As Gmail for the first run's Gmail form (whose server settings are fixed to Google's), a
# local-only process is pointed at it with HASKAP_GMAIL_SMTP_STANDIN (gmail_env):
#     smtp = SMTPStandin(username="owner@gmail.com", password="abcdefghijklmnop")
#     monkeypatch.setenv(*smtp.gmail_env())

from __future__ import annotations

import base64
import email
import re
import socketserver
import threading


# The SMTP stand-in, serving on a daemon thread from construction until close().
# State: the accepted username and password, every message received, every login user, and the
#   refusal switches (refuse_auth, refuse_recipients, needs_app_password).
class SMTPStandin:
    # Starts the server on a free port of 127.0.0.1 accepting `username` and `password`.
    def __init__(self, username: str = "haskap-mailer", password: str = "smtp-pass-123456"):
        self.username, self.password = username, password
        self.messages: list[dict] = []
        self.logins: list[str] = []
        self.refuse_auth = False
        self.refuse_recipients: set[str] = set()
        self.needs_app_password: set[str] = set()
        outer = self

        # One SMTP session's handler.
        class H(socketserver.StreamRequestHandler):
            # Writes one reply line.
            def say(self, line: str) -> None:
                self.wfile.write((line + "\r\n").encode())

            # Runs the session: greets, then answers each command until QUIT or the client closes; DATA is
            # parsed as an email and kept with its recipients, subject and decoded body.
            def handle(self):
                self.say("220 standin ESMTP")
                rcpt: list[str] = []
                while line := self.rfile.readline().decode().rstrip("\r\n"):
                    verb = line.split(" ", 1)[0].upper()
                    if verb in ("EHLO", "HELO"):
                        self.wfile.write(b"250-standin\r\n250 AUTH PLAIN\r\n")
                    elif verb == "AUTH":
                        parts = base64.b64decode(line.split(" ")[2]).split(b"\0")
                        user, pw = parts[1].decode(), parts[2].decode()
                        outer.logins.append(user)
                        ok = (user, pw) == (outer.username, outer.password) and not outer.refuse_auth
                        if ok:
                            self.say("235 2.7.0 Accepted")
                        elif pw in outer.needs_app_password:
                            self.say("534-5.7.9 Application-specific password required. For "
                                     "more information, go to")
                            self.say("534 5.7.9  https://support.google.com/mail/"
                                     "?p=InvalidSecondFactor standin")
                        else:
                            self.say("535-5.7.8 Username and Password not accepted. For more "
                                     "information, go to")
                            self.say("535 5.7.8  https://support.google.com/mail/"
                                     "?p=BadCredentials standin")
                    elif verb == "RCPT":
                        to = re.sub(r"^RCPT TO:\s*<?|>.*$", "", line, flags=re.IGNORECASE)
                        if to.lower() in outer.refuse_recipients:
                            self.say("550 5.1.1 no such user")
                        else:
                            rcpt.append(to)
                            self.say("250 ok")
                    elif verb == "DATA":
                        self.say("354 go ahead")
                        data = []
                        while (chunk := self.rfile.readline()) not in (b".\r\n", b""):
                            data.append(chunk)
                        raw = b"".join(data).decode()
                        msg = email.message_from_string(raw)
                        body = msg.get_payload(decode=True)
                        outer.messages.append({"to": rcpt[:], "raw": raw,
                                               "subject": str(msg["Subject"] or ""),
                                               "body": body.decode() if body else ""})
                        self.say("250 queued")
                    elif verb == "QUIT":
                        self.say("221 bye")
                        return
                    else:
                        self.say("250 ok")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    # The messages sent to `address` (case-insensitive).
    def to(self, address: str) -> list[dict]:
        return [m for m in self.messages if address.lower() in (t.lower() for t in m["to"])]

    # The six-digit code in the last message sent to `address`.
    # Errors: AssertionError when there is no message to it or it holds no code.
    def code_for(self, address: str) -> str:
        found = self.to(address)
        assert found, f"no message to {address}"
        m = re.search(r"Your Haskap code is (\d{6})\.", found[-1]["body"])
        assert m, found[-1]["body"]
        return m.group(1)

    # Saves Haskap's mail settings pointed at this stand-in.
    def configure(self, *, sender: str = "haskap@example.org") -> None:
        from harness.access import config

        config.configure_mail(sender=sender, host="127.0.0.1", port=self.port, security="none",
                              username=self.username, password=self.password, preset="other")

    # The variable (name, value) that makes a local-only Haskap send Gmail's mail here.
    def gmail_env(self) -> tuple[str, str]:
        return "HASKAP_GMAIL_SMTP_STANDIN", f"127.0.0.1:{self.port}"

    # Stops the server.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


_HELD: list = []


# A port on 127.0.0.1 that nothing listens on (connection refused). Kept bound, never listening,
# for the rest of the process: released, it could be handed to a server of this run or another
# before the test connects (and then it would not be refused).
def closed_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    _HELD.append(s)
    return s.getsockname()[1]
