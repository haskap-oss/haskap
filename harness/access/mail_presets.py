# harness/access/mail_presets.py
# Purpose: The mail services a sign-in code can be sent through, and their fixed settings.
# Used by: harness.ui.server, harness.ui.setup_routes, harness.access.config, harness.access.login,
#   harness.access.mailer, harness.access.web.
#
# Gmail is the one way the first-run page offers: the owner's address is a
# Google account (Gmail or Google Workspace), Haskap signs in to Google's SMTP
# server as that account with an app password the owner makes for Haskap, and
# sends each code from that address to that address. The server settings are
# fixed here (GMAIL: smtp.gmail.com, TLS on port 465) and never shown.
# google_problem() refuses an address that is certainly not a Google account (a
# well-known domain of another mail service); any other domain may be a Google
# Workspace domain, so it is allowed and Gmail itself says when it is not.
#
# The other entries are kept for installations already set up with another
# service, and for the recovery page's advanced mail settings (./setup.sh
# recover-owner): the server, port and encryption each service publishes for
# sending from an application, and the credential it takes, in a sentence.
# Checked against each service's own pages (help_url) on 2026-10-08.
# Outlook.com and Hotmail personal accounts accept only Microsoft's OAuth
# sign-in for SMTP, so the Microsoft entry is for work or school mailboxes
# whose administrator allows SMTP AUTH.
#
# Nothing here is a secret and nothing is sent anywhere: the page fills its
# form with these values; the person enters their own address and credential
# (saved by harness.access.config).

from __future__ import annotations

PRESETS: list[dict] = [
    {"id": "gmail", "name": "Gmail or Google Workspace",
     "host": "smtp.gmail.com", "port": 465, "security": "tls", "username": "address",
     "password_label": "Gmail app password",
     "password_help": "Google creates this separate password so Haskap can connect to Gmail "
                      "and send your sign-in codes. It is different from your Haskap password "
                      "and your normal Google password. Turn on Google 2-Step Verification, "
                      "create an app password named Haskap at myaccount.google.com/apppasswords, "
                      "then paste it here.",
     "help_url": "https://myaccount.google.com/apppasswords"},
    {"id": "microsoft365", "name": "Outlook / Microsoft 365 (work or school)",
     "host": "smtp.office365.com", "port": 587, "security": "starttls", "username": "address",
     "password_label": "Password",
     "password_help": "The mailbox's password; an administrator must allow SMTP AUTH for this "
                      "mailbox (personal Outlook.com accounts cannot send this way).",
     "help_url": "https://learn.microsoft.com/en-us/exchange/mail-flow-best-practices/"
                 "how-to-set-up-a-multifunction-device-or-application-to-send-email-using-"
                 "microsoft-365-or-office-365"},
    {"id": "icloud", "name": "iCloud Mail",
     "host": "smtp.mail.me.com", "port": 587, "security": "starttls", "username": "address",
     "password_label": "App-specific password",
     "password_help": "Make an app-specific password at account.apple.com under Sign-In and "
                      "Security (the Apple Account needs two-factor authentication).",
     "help_url": "https://support.apple.com/en-us/102654"},
    {"id": "fastmail", "name": "Fastmail",
     "host": "smtp.fastmail.com", "port": 465, "security": "tls", "username": "address",
     "password_label": "App password",
     "password_help": "Make an app password under Settings, Privacy & Security, Manage app "
                      "passwords; your normal Fastmail password does not work here.",
     "help_url": "https://www.fastmail.help/hc/en-us/articles/360058752854-App-passwords"},
    {"id": "zoho", "name": "Zoho Mail",
     "host": "smtp.zoho.com", "port": 465, "security": "tls", "username": "address",
     "password_label": "Application-specific password",
     "password_help": "Make an application-specific password in Zoho's account security "
                      "settings (paid domain plans use smtppro.zoho.com; other regions use "
                      "their own server, such as smtp.zoho.eu).",
     "help_url": "https://www.zoho.com/mail/help/zoho-smtp.html"},
    {"id": "other", "name": "Another mail server",
     "host": "", "port": 587, "security": "starttls", "username": "",
     "password_label": "Password",
     "password_help": "The password the server takes for sending; where the service offers app "
                      "passwords, make one for Haskap instead of using your main password.",
     "help_url": ""},
]


# Returns: The preset with this id, or None.
def by_id(preset_id: str) -> dict | None:
    return next((p for p in PRESETS if p["id"] == preset_id), None)


GMAIL = by_id("gmail")
APP_PASSWORDS_URL = "https://myaccount.google.com/apppasswords"

# Addresses that are certainly not a Google account with Gmail: the
# well-known domains of other mail services. Any other domain may be a Google
# Workspace domain.
NOT_GOOGLE = frozenset({
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com", "yahoo.com",
    "yahoo.co.uk", "ymail.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me",
    "protonmail.com", "pm.me", "fastmail.com", "fastmail.fm", "zoho.com", "zohomail.com",
    "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com", "yandex.com", "yandex.ru",
    "tutanota.com", "tuta.io", "hey.com", "qq.com", "163.com", "naver.com"})


# Returns: Why address cannot send through Gmail (its domain is in
#   NOT_GOOGLE), or "" when it may.
def google_problem(address: str) -> str:
    domain = (address or "").rsplit("@", 1)[-1].strip().lower()
    if domain in NOT_GOOGLE:
        return "Use a Gmail or Google Workspace address: Haskap sends your codes through Gmail."
    return ""


APP_PASSWORDS_UNAVAILABLE = (
    "Gmail accepts only an app password for this account. Create one at Create Gmail app "
    "password and paste it here, not your normal Google password. If Google offers no app "
    "passwords for this account, turn on 2-Step Verification for it first; for a work or "
    "school account, ask its Google Workspace administrator to allow app passwords. "
    "Accounts in Google's Advanced Protection Program cannot make them: use another Google "
    "account's address.")


# Returns: (field to fix, sentence) for a failed Gmail delivery of this
#   mailer.MailError kind, for the setup and sign-in pages; the field is "" for
#   a connection failure.
def gmail_failure(kind: str, address: str = "") -> tuple[str, str]:
    if kind == "auth":
        text = ("Gmail did not accept this app password. Create a new one and paste it here; "
                "your normal Google password does not work.")
        domain = (address or "").rsplit("@", 1)[-1].lower()
        if domain and domain not in ("gmail.com", "googlemail.com"):
            text += f" Check too that {address} is a Google account (Google Workspace)."
        return "app_password", text
    if kind == "app_password_required":
        return "app_password", APP_PASSWORDS_UNAVAILABLE
    if kind in ("recipient", "sender"):
        return "email", ("Gmail refused this address. Check it, and that it is the address of "
                         "the Google account the app password belongs to.")
    if kind == "config":
        return "app_password", "Paste the Gmail app password."
    return "", ("Haskap could not reach Gmail (smtp.gmail.com). Check that this computer is "
                "connected to the internet, then send the code again.")


# Returns: True when SMTP mail settings use the gmail preset or Gmail's host.
def is_gmail(mail) -> bool:
    return (mail.preset == "gmail" or (mail.host or "").lower() == GMAIL["host"]) \
        and mail.transport == "smtp"


# Returns: The preset id saved settings came from, by their server (Zoho
#   regional and smtppro hosts included), else "other".
def guess(host: str) -> str:
    host = (host or "").strip().lower()
    for p in PRESETS:
        if p["host"] and (host == p["host"] or (
                p["id"] == "zoho" and host.startswith(("smtp.zoho.", "smtppro.zoho.")))):
            return p["id"]
    return "other"
