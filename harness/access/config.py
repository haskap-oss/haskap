# harness/access/config.py
# Purpose: Reads and saves the sign-in settings: how codes are emailed and how long sessions last.
# Used by: harness.ui.server, harness.access.commands, harness.access.login, harness.access.mailer, harness.access.sessions and 4 other modules.
#
# Two kinds of file, so the credential never travels with the rest:
#   * access.json: the mail server's public settings (a mail section: server,
#     port, encryption, sender address, username) and the session lifetimes.
#     Nothing secret.
#   * smtp-password: the mail account's credential (usually a Gmail app
#     password made for Haskap), 0600. Read only by smtp_password() for the mail
#     transport; status() and MailSettings.public() report only whether one is
#     saved.
#
# A file whose version is not VERSION was saved by an unsupported development
# version: it is not read (load() gives the defaults and says so, UNSUPPORTED),
# never converted, and renamed aside (.unsupported-<time>) before a save. A file
# that is not a JSON object is renamed aside (.malformed-<time>) before a save,
# never overwritten.

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.access import files
from harness.runtime import file_lock

VERSION = 2
# What the pages and ./setup.sh status say about a settings file of another version.
UNSUPPORTED = "This setting was saved by an unsupported development version; set it again."
DEFAULT_IDLE_DAYS = 14.0
DEFAULT_MAX_AGE_DAYS = 90.0
LONGEST_DAYS = 400.0
# starttls: plain connection upgraded with STARTTLS (port 587); tls: TLS from
# the first byte (port 465); none: no TLS, for a mail relay on this computer
# only.
SECURITY = ("starttls", "tls", "none")
_CREDENTIAL = re.compile(r"^[\x20-\x7e]{1,512}$")
EMAIL = re.compile(r"^[^@\s\x00-\x1f]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?"
                   r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)+$")
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$|^\[[0-9a-fA-F:.]+\]$")


# A setting that cannot be saved; the message says what is wrong and never
# contains a credential.
class ConfigError(ValueError):
    pass


# Returns: access.json in the settings folder.
def config_path() -> Path:
    return files.config_dir() / "access.json"


# Returns: smtp-password in the settings folder.
def smtp_password_path() -> Path:
    return files.config_dir() / "smtp-password"


# Returns: access-sessions.json in the settings folder.
def sessions_path() -> Path:
    return files.config_dir() / "access-sessions.json"


# Returns: The address as stored and compared: trimmed, the domain lowercased
#   (the local part kept as typed: some servers distinguish its case).
def normalise_email(text: str) -> str:
    text = (text or "").strip()
    if "@" not in text:
        return text
    local, domain = text.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


# Returns: True when text matches EMAIL and is at most 254 characters.
def valid_email(text: str) -> bool:
    return bool(EMAIL.match(text or "")) and len(text) <= 254


# How sign-in codes are emailed. transport is "smtp" once set up, else "".
# A local-only process (the demo, the tests) writes codes to its outbox
# instead (harness.access.mailer.transport_in_use).
@dataclass(frozen=True)
class MailSettings:
    # "smtp" once set up, else "".
    transport: str = ""
    sender: str = ""
    host: str = ""
    port: int = 587
    security: str = "starttls"
    username: str = ""
    timeout: float = 20.0
    preset: str = ""

    # Returns: The settings a page may show: never the password, only whether one
    #   is saved.
    def public(self) -> dict:
        return {"transport": self.transport, "sender": self.sender, "host": self.host,
                "port": self.port, "security": self.security, "username": self.username,
                "preset": self.preset, "password_saved": bool(smtp_password())}


# The saved sign-in settings: mail settings and session lifetimes in days.
# unsupported is True when access.json has another version than VERSION: the
# rest are then the defaults.
@dataclass(frozen=True)
class AccessConfig:
    mail: MailSettings = field(default_factory=MailSettings)
    idle_days: float = DEFAULT_IDLE_DAYS
    max_age_days: float = DEFAULT_MAX_AGE_DAYS
    unsupported: bool = False

    # Returns: The idle timeout in seconds.
    @property
    def idle_seconds(self) -> float:
        return self.idle_days * 86400

    # Returns: The maximum session age in seconds.
    @property
    def max_age_seconds(self) -> float:
        return self.max_age_days * 86400


# ------------------------------------------------------------------ validation

# Returns: True for 127.0.0.1, localhost or ::1 (brackets ignored).
def _is_loopback_host(host: str) -> bool:
    return host.strip("[]").lower() in ("127.0.0.1", "localhost", "::1")


# Lists what stops a sign-in code from being emailed with these settings
# (default: the saved ones), in words for the page and the terminal. Whether
# the server accepts them shows only when a code is sent.
# Returns: Sentences; empty when complete. Unencrypted mail is accepted only to
#   a loopback host; a username needs a saved password.
def mail_problems(mail: MailSettings | None = None) -> list[str]:
    mail = load().mail if mail is None else mail
    if mail.transport != "smtp":
        return ["No mail service is set up to send sign-in codes."]
    out = []
    if not mail.host or not _HOST.match(mail.host):
        out.append("No mail server is set.")
    if not valid_email(mail.sender):
        out.append("No sender address is set.")
    if not 1 <= int(mail.port) <= 65535:
        out.append(f"The port {mail.port} is not between 1 and 65535.")
    if mail.security not in SECURITY:
        out.append(f"The encryption {mail.security!r} is not one of STARTTLS, TLS or none.")
    elif mail.security == "none" and mail.host and not _is_loopback_host(mail.host):
        out.append("Mail without encryption is allowed only to a relay on this computer.")
    if mail.username and not smtp_password():
        out.append("No password is saved for the mail account.")
    if not 1 <= float(mail.timeout) <= 120:
        out.append("The mail timeout must be between 1 and 120 seconds.")
    return out


# Returns: True when mail_problems() finds nothing.
def mail_ready(mail: MailSettings | None = None) -> bool:
    return not mail_problems(mail)


# Returns: What is wrong with these session lifetimes (each more than 0 and at
#   most LONGEST_DAYS, idle no longer than the maximum age); empty when valid.
def lifetime_problems(idle_days: float, max_age_days: float) -> list[str]:
    out = []
    if not 0 < idle_days <= LONGEST_DAYS:
        out.append(f"The idle timeout must be more than 0 and at most {LONGEST_DAYS:g} days.")
    if not 0 < max_age_days <= LONGEST_DAYS:
        out.append(f"The maximum session age must be more than 0 and at most "
                   f"{LONGEST_DAYS:g} days.")
    if idle_days > max_age_days:
        out.append("The idle timeout cannot be longer than the maximum session age.")
    return out


# Returns: The mail and lifetime problems of cfg (default: the saved settings),
#   after UNSUPPORTED when the saved file has another version.
def problems(cfg: AccessConfig | None = None) -> list[str]:
    cfg = load() if cfg is None else cfg
    return (([UNSUPPORTED] if cfg.unsupported else []) + mail_problems(cfg.mail)
            + lifetime_problems(cfg.idle_days, cfg.max_age_days))


# ------------------------------------------------------------------ storage

# Returns: value as a float, or default when it is not a number.
def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# Returns: The saved settings. A missing or unreadable file, or a missing
#   value, gives the defaults. A file whose version is not VERSION (or that
#   has none) gives the defaults with unsupported True: nothing in it is used.
def load() -> AccessConfig:
    raw = files.read_json(config_path())
    if raw and not _current(raw):
        return AccessConfig(unsupported=True)
    m = raw.get("mail") if isinstance(raw.get("mail"), dict) else {}
    mail = MailSettings(
        transport=str(m.get("transport") or ""), sender=str(m.get("sender") or ""),
        host=str(m.get("host") or ""), port=int(_number(m.get("port"), 587)),
        security=str(m.get("security") or "starttls"), username=str(m.get("username") or ""),
        timeout=_number(m.get("timeout"), 20.0), preset=str(m.get("preset") or ""))
    return AccessConfig(mail=mail, idle_days=_number(raw.get("idle_days"), DEFAULT_IDLE_DAYS),
                        max_age_days=_number(raw.get("max_age_days"), DEFAULT_MAX_AGE_DAYS))


# Returns: True when a settings object has this version's VERSION (a number,
#   not a bool).
def _current(raw: dict) -> bool:
    v = raw.get("version")
    return isinstance(v, int) and not isinstance(v, bool) and v == VERSION


# Returns: (load(), "") or, when the file exists but is not a JSON object,
#   (load(), a sentence saying it could not be read and will be kept aside),
#   or, for a file of another version, (load(), UNSUPPORTED).
def load_checked() -> tuple[AccessConfig, str]:
    path = config_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return load(), (f"The saved sign-in settings ({path.name}) could not be read. Saving "
                            "new settings keeps that file beside them, renamed, and starts "
                            "afresh.")
    cfg = load()
    return cfg, (UNSUPPORTED if cfg.unsupported else "")


# Renames a settings file that is not a JSON object aside
# (<name>.malformed-<time>), or one of another version (<name>.unsupported-<time>),
# so a save neither overwrites nor converts it.
# Returns: The new path, or None when nothing was renamed.
def _keep_malformed(path: Path) -> Path | None:
    if not path.exists():
        return None
    why = "malformed"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if _current(data):
                return None
            why = "unsupported"
    except (OSError, ValueError):
        pass
    kept = path.with_name(f"{path.name}.{why}-{time.strftime('%Y%m%d-%H%M%S')}")
    file_lock.replace(path, kept)
    return kept


# Writes the settings under the file's lock, keeping every other key of the
# saved file; renames a malformed file, or one of another version, aside first.
def _save(cfg: AccessConfig) -> None:
    _keep_malformed(config_path())
    with files.locked(config_path()):
        kept = files.read_json(config_path())
        m = cfg.mail
        kept.update({"version": VERSION, "idle_days": cfg.idle_days,
                     "max_age_days": cfg.max_age_days,
                     "mail": {"transport": m.transport, "sender": m.sender, "host": m.host,
                              "port": m.port, "security": m.security, "username": m.username,
                              "timeout": m.timeout, "preset": m.preset}})
        files.write_json(config_path(), kept)


# Returns: The saved mail credential (trailing newline removed), or "" when
#   none can be read. For the mail transport only.
def smtp_password() -> str:
    try:
        return smtp_password_path().read_text(encoding="utf-8").rstrip("\r\n")
    except OSError:
        return ""


# Checks SMTP settings for sending sign-in codes, without saving anything, so a
# code can be sent with them first.
# Inputs: password None keeps the saved credential; "" removes it. port
#   defaults to 465 for tls, else 587.
# Returns: (the settings, the credential to send with: password, or the saved
#   one when password is None).
# Errors: Raises ConfigError for a password that is not printable or has
#   surrounding spaces, for any mail_problems() finding, or when a username has
#   no password.
def check_mail(*, sender: str, host: str, port: int | None = None,
               security: str = "starttls", username: str = "",
               password: str | None = None, preset: str = "",
               timeout: float = 20.0) -> tuple[MailSettings, str]:
    security = (security or "starttls").strip().lower()
    if port is None:
        port = 465 if security == "tls" else 587
    mail = MailSettings(transport="smtp", sender=normalise_email(sender),
                        host=(host or "").strip().lower(), port=int(port), security=security,
                        username=(username or "").strip(), timeout=float(timeout),
                        preset=(preset or "")[:40])
    if password and (not _CREDENTIAL.match(password) or password != password.strip()):
        raise ConfigError("the mail password must be printable characters, with no spaces "
                          "at either end")
    found = [p for p in mail_problems(mail) if "No password is saved" not in p]
    if mail.username and password is None and not smtp_password():
        found.append("Enter the mail account's password.")
    if mail.username and password == "":
        found.append("Enter the mail account's password.")
    if found:
        raise ConfigError(" ".join(found))
    return mail, (smtp_password() if password is None else password)


# Saves SMTP settings for sending sign-in codes (checked by check_mail).
# Inputs: as check_mail.
# Returns: The new settings.
# Errors: Raises ConfigError through check_mail.
# Side effects: Writes or removes smtp-password; writes access.json.
def configure_mail(*, sender: str, host: str, port: int | None = None,
                   security: str = "starttls", username: str = "",
                   password: str | None = None, preset: str = "",
                   timeout: float = 20.0) -> AccessConfig:
    mail, _secret = check_mail(sender=sender, host=host, port=port, security=security,
                               username=username, password=password, preset=preset,
                               timeout=timeout)
    if password is not None:
        if password:
            files.write_text(smtp_password_path(), password)
        else:
            files.remove(smtp_password_path())
    cfg = load()
    new = AccessConfig(mail=mail, idle_days=cfg.idle_days, max_age_days=cfg.max_age_days)
    _save(new)
    return new


# Returns: A pasted Gmail app password with every space removed.
# Errors: Raises ConfigError when the rest is not 1 to 512 printable characters.
def app_password(text: str) -> str:
    pw = "".join((text or "").split())
    if pw and not _CREDENTIAL.match(pw):
        raise ConfigError("the app password must be printable characters")
    return pw


# Returns: Unsaved MailSettings for sending through Gmail as address: Google's
#   server, TLS on port 465 (mail_presets.GMAIL), the address as sender and
#   username.
def gmail_settings(address: str) -> MailSettings:
    from harness.access import mail_presets

    g = mail_presets.GMAIL
    address = normalise_email(address)
    return MailSettings(transport="smtp", sender=address, host=g["host"], port=g["port"],
                        security=g["security"], username=address, preset="gmail")


# Saves Gmail as the way codes are sent, as address.
# Inputs: password None keeps the saved app password.
# Returns: The new settings.
# Errors: Raises ConfigError through app_password() and configure_mail() (also
#   when password is None and none is saved).
def configure_gmail(address: str, password: str | None) -> AccessConfig:
    m = gmail_settings(address)
    return configure_mail(sender=m.sender, host=m.host, port=m.port, security=m.security,
                          username=m.username,
                          password=app_password(password) if password is not None else None,
                          preset="gmail")


# Returns: True when Gmail is saved as the transport with an app password and
#   address (normalised, case-insensitive) as sender.
def gmail_saved_for(address: str) -> bool:
    from harness.access import mail_presets

    m = load().mail
    return (mail_presets.is_gmail(m) and bool(smtp_password())
            and m.sender.lower() == normalise_email(address).lower())


# Saves the session lifetimes (None keeps the saved value).
# Returns: The new settings.
# Errors: Raises ConfigError for lifetime_problems() findings.
def configure_sessions(*, idle_days: float | None = None,
                       max_age_days: float | None = None) -> AccessConfig:
    cfg = load()
    idle = cfg.idle_days if idle_days is None else float(idle_days)
    longest = cfg.max_age_days if max_age_days is None else float(max_age_days)
    found = lifetime_problems(idle, longest)
    if found:
        raise ConfigError(" ".join(found))
    new = AccessConfig(mail=cfg.mail, idle_days=idle, max_age_days=longest)
    _save(new)
    return new


# Returns: The settings as a person needs them (mail public view, readiness,
#   the transport in use, problems, lifetimes, whether the saved file is of an
#   unsupported version). Never a credential.
def status() -> dict:
    from harness.access import mailer

    cfg = load()
    return {"mail": {**cfg.mail.public(), "ready": mail_ready(cfg.mail),
                     "in_use": mailer.transport_in_use(cfg.mail),
                     "problems": mail_problems(cfg.mail)},
            "sessions": {"idle_days": cfg.idle_days, "max_age_days": cfg.max_age_days},
            "unsupported": cfg.unsupported,
            "problems": problems(cfg)}
