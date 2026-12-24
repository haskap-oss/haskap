# harness/access/mailer.py
# Purpose: Sends the sign-in code email.
# Used by: harness.access.config, harness.access.login.
#
# Uses smtplib with TLS from the first byte (port 465) or STARTTLS (port 587),
# the account's login, and a timeout on every step; unencrypted mail only to a
# relay on a loopback address. Every failure is a MailError whose kind says
# what to fix: auth (the server refused the username or credential),
# app_password_required (Gmail's 534 5.7.9 "Application-specific password
# required"), connect (nothing answered, the name was not found, or it timed
# out), tls (the encrypted connection failed), sender or recipient (the server
# refused an address), config (settings incomplete, or a non-loopback server in
# a local-only process), other.
#
# A local-only process (HASKAP_LOCAL_ONLY=1: the demo and the tests) never
# reaches a mail server other than one on a loopback address. With Gmail saved
# and HASKAP_GMAIL_SMTP_STANDIN=127.0.0.1:<port> set, it sends to that stand-in
# (plain SMTP on loopback; the saved settings still name Google's). With other
# settings it sends to a loopback server the settings name, and otherwise
# writes each message as a JSON file under <state>/outbox/ (0600 in a 0700
# directory). A process that is not local-only never uses that folder.
#
# The message holds the code, the address where it is to be entered, its
# expiry, and what to do about a code nobody asked for. Error messages name
# what failed, never the code or a password.

from __future__ import annotations

import os
import secrets
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from urllib.parse import urlsplit

from harness.access import config, files, mail_presets
from harness.paths import local_only

GMAIL_STANDIN_ENV = "HASKAP_GMAIL_SMTP_STANDIN"
NATIVE_DESKTOP_ENV = "HASKAP_NATIVE_DESKTOP"

SUBJECT = "Haskap OSS sign-in code"
OUTBOX_SENDER = "haskap@localhost"
# What each code is called, in the subject ("Haskap OSS <name>") and the first line.
PURPOSES = {
    "sign_in": "sign-in code",
    "enroll": "setup code",
    "account": "setup code",
    "recover": "recovery code",
    "password": "code to change your password",
    "email": "code to change your email address",
    "crews": "code to turn on Crews",
}


# Returns: The name of purpose's words in mail_words: adding sign-in ("account") is setup.
def _key(purpose: str) -> str:
    return {"account": "enroll"}.get(purpose, purpose if purpose in PURPOSES else "sign_in")


# The code could not be sent; kind says why (see the top of this file). The
# message never contains the code or a password.
class MailError(RuntimeError):
    # Stores the message and kind.
    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


# Returns: <state>/outbox, where local-only processes write messages.
def outbox_dir() -> Path:
    from harness.paths import state_dir

    return state_dir() / "outbox"


# Returns: True for 127.0.0.1, localhost or ::1 (brackets ignored).
def _is_loopback_host(host: str) -> bool:
    return host.strip("[]").lower() in ("127.0.0.1", "localhost", "::1")


# Returns: (host, port) of the Gmail stand-in from HASKAP_GMAIL_SMTP_STANDIN,
#   only in a local-only process with Gmail settings and a loopback host; else
#   None.
def _gmail_standin(mail: config.MailSettings) -> tuple[str, int] | None:

    raw = os.environ.get(GMAIL_STANDIN_ENV) or ""
    if not (local_only() and raw and mail_presets.is_gmail(mail)):
        return None
    host, _, port = raw.rpartition(":")
    if not (_is_loopback_host(host) and port.isdigit()):
        return None
    return host, int(port)


# Returns: In a local-only process, "smtp" for SMTP settings naming a loopback
#   server or with a Gmail stand-in, else "outbox". Otherwise "smtp" for SMTP
#   settings, else "" (nothing can send).
def transport_in_use(mail: config.MailSettings) -> str:
    if local_only():
        if mail.transport == "smtp" and (_is_loopback_host(mail.host)
                                         or _gmail_standin(mail) is not None):
            return "smtp"
        return "outbox"
    return "smtp" if mail.transport == "smtp" else ""


# Returns: "native" (the Mac app's local process), "native-windows" (the Windows app's),
#   "native-linux" or "container" (the desktop app's private Linux container) when the code was
#   asked for from that app's own window, else "". Only "native" names a Mac.
# Only the desktop runtimes set this process context (harness.runtime.desktop_host); a
# renderer header never changes it. Keep remote-browser origins visible even when its
# server is behind a desktop app. This affects wording alone, never the login's actual
# origin or binding.
def _desktop_mail(origin: str) -> str:
    from harness.runtime import desktop_host

    which = desktop_host.kind()
    if not which:
        return ""
    return which if _loopback_origin(origin) else ""


# Returns: True for "" (no origin was recorded) or a plain http(s) origin on a loopback host
#   without user info; False for anything else, malformed included.
def _loopback_origin(origin: str) -> bool:
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme in {"http", "https"} and parsed.hostname is not None
                and _is_loopback_host(parsed.hostname)
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


# Returns: The message text: the code and what it is for (PURPOSES), where to enter it, its
#   expiry, and what to do about a code nobody asked for.
# Where: in the app when the code was asked for from the desktop app's own window; for an
#   ordinary install on this computer, the Haskap OSS app or the page's own address (the
#   person may use either); any other address is always named, so a page elsewhere asking for
#   the code stands out.
# In the language Haskap's page is shown in (lang; by default the one in force), when the page is
#   translated into it (harness.ui.words.translated): the message in that language alone
#   (harness.access.mail_words), its menu names as the page says them; any other language
#   (one only Haskap's agents speak) gets the English, as its page is.
def body(code: str, *, minutes: int = 10, origin: str = "", purpose: str = "sign_in",
         lang: str | None = None) -> str:
    desktop = _desktop_mail(origin)
    if desktop == "native":
        where, key = "Enter it only in the Haskap OSS app on the Mac where you asked for it.", "mac"
    elif desktop:
        # The app's own window on Linux, Windows or a Mac: the app, not a browser address.
        where, key = ("Enter it only in the Haskap OSS app on the computer where you asked for "
                      "it."), "app"
    elif origin and _loopback_origin(origin):
        where, key = ("Enter it only in Haskap OSS on the computer where you asked for it: in the "
                      f"Haskap OSS app, or in your browser at {origin}."), "local"
    elif origin:
        where, key = f"Enter it only on the Haskap OSS page at {origin}.", "page"
    else:
        where, key = "Enter it only in Haskap OSS on the computer where you asked for it.", "here"
    name = PURPOSES.get(purpose, PURPOSES["sign_in"])
    english = (f"Your Haskap OSS {name} is {code}.\n\n"
               f"{where} It expires in {minutes} minutes and works once.\n\n"
               "Didn't ask for this code? Don't share it with anyone. Someone who knows your "
               "Haskap OSS password may be trying to get in, so change your password in Haskap "
               "OSS under Settings, Access & devices.\n")
    w = _words(lang)
    if w is None:
        return english
    named = w[_key(purpose)]
    return (w["code"].format(name=named, code=code) + "\n\n"
            + w[key].format(origin=origin) + " " + w["expires"].format(minutes=minutes) + "\n\n"
            + w["warn"] + "\n")


# Returns: The words of language ``lang`` (by default the one in force, harness.runtime.language)
#   for the code email, the page's names for Settings and Access & devices in its warning; or
#   None for English, a language Haskap's page is not translated into, or one with none.
def _words(lang: str | None) -> dict | None:
    from harness.access import mail_words
    from harness.ui import words as page_words

    if lang is None:
        try:
            from harness.runtime import language

            lang = language.current()
        except Exception:  # noqa: BLE001 - an unreadable setting: the email stays English
            lang = "en"
    got = mail_words.words(lang)
    if got is None or lang not in page_words.translated():
        return None
    page = page_words.catalogue(lang)
    named = f"{page.get('Settings', 'Settings')}, {page.get('Access & devices', 'Access & devices')}"
    return {**got, "warn": got["warn"].replace("Settings, Access", named)}


# Returns: The language the email is in: its code ("fr"), or "en".
def content_language(lang: str | None = None) -> str:
    from harness.runtime import language

    code = language.current() if lang is None else lang
    return code if _words(code) is not None else "en"


# Returns: The subject of a code email for purpose: "Haskap OSS <what the code is>", or in the
#   language the email is written in (body) that language's.
def subject(purpose: str = "sign_in", lang: str | None = None) -> str:
    english = "Haskap OSS " + PURPOSES.get(purpose, PURPOSES["sign_in"])
    w = _words(lang)
    if w is None:
        return english
    return w["subject"].format(name=w[_key(purpose)])


# Returns: The code email from sender to to, with Subject, Date and Message-ID.
def compose(to: str, code: str, *, sender: str, minutes: int = 10, origin: str = "",
            purpose: str = "sign_in") -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject(purpose)
    msg["From"] = sender
    msg["To"] = to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(sender.rsplit("@", 1)[-1] or "localhost"))
    msg.set_content(body(code, minutes=minutes, origin=origin, purpose=purpose))
    # The language it is written in. (After set_content, which clears every Content- header set
    # before it.)
    msg["Content-Language"] = content_language()
    return msg


# Emails code to to, naming the address (origin) where it is to be entered, so
# a page elsewhere asking for it stands out.
# Inputs: mail and secret are settings and credential to use instead of the
#   saved ones (a Gmail app password being set up or repaired); with mail None
#   the saved settings and password are used.
# Returns: The transport used, "smtp" or "outbox".
# Errors: Raises MailError ("config") when the settings have problems or
#   nothing can send; the MailError kinds from _by_smtp().
# Side effects: Network SMTP, or a file in the outbox.
def send_code(to: str, code: str, origin: str = "", *, purpose: str = "sign_in",
              minutes: int = 10, mail: config.MailSettings | None = None,
              secret: str | None = None) -> str:
    if mail is None:
        mail, secret = config.load().mail, None
    transport = transport_in_use(mail)
    if transport == "outbox":
        _to_outbox(compose(to, code, sender=mail.sender or OUTBOX_SENDER, minutes=minutes,
                           origin=origin, purpose=purpose))
        return "outbox"
    found = [p for p in config.mail_problems(mail)
             if secret is None or "No password is saved" not in p]
    if found or transport != "smtp":
        raise MailError(" ".join(found) or "No mail service is set up to send the code.",
                        "config")
    _by_smtp(compose(to, code, sender=mail.sender, minutes=minutes, origin=origin,
                     purpose=purpose), mail, secret)
    return "smtp"


# Writes msg as a JSON file (0600) in the outbox.
# Returns: Its path.
def _to_outbox(msg: EmailMessage) -> Path:
    path = outbox_dir() / f"{time.time_ns()}-{secrets.token_hex(4)}.json"
    files.write_json(path, {"to": msg["To"], "from": msg["From"], "subject": msg["Subject"],
                            "body": msg.get_content(), "sent_at": time.time()})
    return path


# Returns: True for Gmail's 534 answer (5.7.9, "Application-specific password
#   required") to a password that is not an app password.
def _app_password_required(exc: smtplib.SMTPAuthenticationError) -> bool:
    said = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) \
        else str(exc.smtp_error)
    return exc.smtp_code == 534 and ("5.7.9" in said
                                     or "application-specific password" in said.lower())


# Sends msg through mail's server (or the Gmail stand-in), logging in with
# secret or the saved password when a username is set.
# Errors: Raises MailError ("config") for a non-loopback server in a
#   local-only process, ("tls") for unencrypted mail to a non-loopback server,
#   and maps every smtplib, SSL and socket failure to a MailError with its
#   kind.
# Side effects: Network connection to the mail server.
def _by_smtp(msg: EmailMessage, mail: config.MailSettings, secret: str | None = None) -> None:
    host, port, security = mail.host, mail.port, mail.security
    standin = _gmail_standin(mail)
    if standin is not None:
        host, port, security = standin[0], standin[1], "none"
    if local_only() and not _is_loopback_host(host):
        raise MailError("this Haskap only reaches stand-ins on this computer, so it does not "
                        "send email to another server", "config")
    if security == "none" and not _is_loopback_host(host):
        raise MailError("mail without encryption is allowed only to a relay on this computer",
                        "tls")
    context = ssl.create_default_context()
    where = f"{mail.host}:{mail.port}"
    try:
        if security == "tls":
            server = smtplib.SMTP_SSL(host, port, timeout=mail.timeout, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=mail.timeout)
        with server:
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if mail.username:
                server.login(mail.username, config.smtp_password() if secret is None
                             else secret)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        if _app_password_required(exc):
            raise MailError("the mail server takes only an app password for this account",
                            "app_password_required") from exc
        raise MailError("the mail server refused the username or password", "auth") from exc
    except smtplib.SMTPSenderRefused as exc:
        raise MailError(f"the mail server refused the sender address {mail.sender}; many "
                        "services send only from the signed-in account's own address",
                        "sender") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError("the mail server refused the recipient address", "recipient") from exc
    except smtplib.SMTPNotSupportedError as exc:
        if mail.username and "auth" in str(exc).lower():
            raise MailError("the mail server does not offer a login on this connection; "
                            "check the encryption setting", "tls") from exc
        raise MailError("the mail server does not offer STARTTLS on this port; try TLS on "
                        "port 465", "tls") from exc
    except ssl.SSLError as exc:
        raise MailError("the encrypted connection to the mail server failed; port 465 uses "
                        "TLS from the start and port 587 uses STARTTLS", "tls") from exc
    except TimeoutError as exc:
        raise MailError(f"the mail server {where} did not answer in time", "connect") from exc
    except ConnectionRefusedError as exc:
        raise MailError(f"nothing accepted a connection at {where}", "connect") from exc
    except socket.gaierror as exc:
        raise MailError(f"the mail server name {mail.host} could not be found",
                        "connect") from exc
    except smtplib.SMTPServerDisconnected as exc:
        raise MailError(f"the mail server {where} closed the connection; check the port and "
                        "the encryption setting", "connect") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"the email could not be sent ({type(exc).__name__})",
                        "other") from exc
