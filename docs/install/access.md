# Access

Haskap opens only for its owner. An installation has one owner and no other accounts; there is no registration. There are two ways to own one:

* **Without sign-in**, on the execution computer alone. The setup link opens Haskap in a browser there (also at the end of an SSH tunnel to it, on a computer without a screen), with no email address or password. No other device can open it.
* **With sign-in**: your email address, a password and an emailed code, in every browser. Another device needs it, through the HTTPS gateway, once [remote access](remote.md#https-gateway) is ready; it is off for now.

Start without sign-in and [add it](#adding-sign-in) later, or set it up first.

Signing in to Haskap decides who may use this installation. Connecting a model provider is a separate step, done after sign-in in **Settings > Models** ([providers.md](../models/providers.md)).

## First run

`./setup.sh` installs Haskap, starts it and prints a setup link.

1. On the execution computer, in the checkout, run `./setup.sh`.
2. Open the setup link it prints (`http://127.0.0.1:<port>/#setup=<token>`) in a browser on the execution computer. Setup opens the browser itself when the computer has a display. From another computer, open the link through an SSH tunnel ([remote.md](remote.md#limits)).
3. Click **Start on this computer**.

Haskap opens in that browser, which stays in as any signed-in browser does ([Signed-in browsers](#signed-in-browsers)). To open it in another browser on this computer, or in this one after you signed it out, run `./setup.sh` again (or `./setup.sh link` while Haskap runs): the link opens Haskap there, once. Anyone who can run commands as you on this computer can make that link, as they can read your files.

**Start on this computer** is not offered while other devices can reach Haskap.

### Adding sign-in

Click **Set up sign-in first** on the setup page, or, once Haskap runs, **Add sign-in** in **Settings > Access & devices**:

1. Enter your Gmail address, a Haskap password and a Gmail app password (see below).
2. Click **Send code**.
3. Enter the 6-digit code that Gmail delivers to that address, and click **Continue** (**Add sign-in** in Settings).

If the code does not arrive, look in the spam folder. Everything you did before you added sign-in stays. The browser you added it in stays signed in, every other one is signed out, and from then on links from the terminal no longer open Haskap: every browser signs in. Turning on browser access from other devices, and Crews, need sign-in first.

Haskap asks for three things:

* **Gmail address**: your sign-in address. It must be a Gmail or Google Workspace address. The page refuses the addresses of well-known other mail services (Outlook, Yahoo, iCloud, Proton and others). Haskap sends each code from this address to this address through `smtp.gmail.com` (TLS, port 465).
* **Haskap password**: at least 12 characters, with at least 5 different characters, not built from your email address, not only digits, and not one of the very common passwords that Haskap checks (a short list). Haskap keeps only its scrypt hash.
* **Gmail app password**: a separate password that Google makes so that Haskap can send mail from your Gmail account. It is not your Haskap password and not your Google password. Turn on Google 2-Step Verification, then make an app password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords) (the page's **Create Gmail app password** link) and paste it. Spaces do not matter. Haskap saves it only after Gmail accepted it.

An app password lets its holder send mail from the Gmail account. You can revoke it on the same Google page at any time. Haskap does not use Google Cloud projects or OAuth clients, and ships no mail account of its own.

**Send code** tests the app password by sending the first code with it. A refusal is shown beside the field to fix, and what was valid stays filled in:

| Gmail answer | What to do |
|---|---|
| 535: username and password not accepted | Make a new app password. Your normal Google password does not work. |
| 534: application-specific password required | Paste an app password. If Google offers none, turn on 2-Step Verification. For a work or school account, ask the Workspace administrator to allow app passwords. Accounts in Google's Advanced Protection Program cannot make them: use another Google account. |
| No answer | Check that the execution computer is connected to the internet, then send the code again. |

The setup page and **Add sign-in** offer Gmail only. Other mail services are experimental and are available only to an installation that already uses one, and in recovery ([Recovery](#recovery)).

### The setup link

* Only the terminal that made the link shows it: `./setup.sh`, `./setup.sh link`, or `harness ui` while no owner with sign-in exists (only when its output is a terminal). The token is in the address fragment, which the browser does not send to any server.
* When `./setup.sh` or `harness ui --open` opens the browser, it gives the browser a private page (mode 0600) in the settings folder that opens the link, never the link itself, because other users of the computer can read a program's command line. The page is removed when the setup page opens, when a newer link is made, or when setup ends.
* Any program on the execution computer that has the link can use it. Do not copy the link to a file or a message that other people can read.
* It works only in a browser on the execution computer that connects directly, or through an SSH tunnel to it. It does not work through the HTTPS gateway.
* It is valid for two hours. A newer link replaces it. It is spent when Haskap is started or the owner is enrolled.
* On the first run it opens only the setup page. While Haskap has no sign-in, a new link opens Haskap itself, in one browser. With sign-in, no link opens Haskap: only the emailed code signs a browser in.

What the page took is kept. A failed delivery, a closed tab or a restart of Haskap loses only the code: send it again. If you run `./setup.sh` again before you finish, it prints a new link (the old one stops working) that continues with the saved entries, for up to seven days. After an owner with sign-in exists, `./setup.sh` opens the sign-in page and makes no setup link, and nobody can create another account.

## Signing in

With sign-in set up, every sign-in has two steps:

1. Enter the owner's email address and password. A correct password opens nothing by itself: it only makes Haskap email a 6-digit code to the owner's stored address, never to an address in the request.
2. Enter the code.

Rules for the code:

* It is valid for 10 minutes and works once.
* It works only in the browser tab that gave the password.
* Five wrong codes end the sign-in.
* **Resend code** is available 30 seconds after the last code. An address receives at most 10 codes and 5 resends an hour.
* A restart of Haskap ends every sign-in in progress.

A wrong address or password gets the same message, whatever was wrong. After 5 failed tries for one account from one address in 15 minutes (or 20 from one address), sign-in from there waits. Each try is counted before its password is checked. A correct password clears that account's count and is not counted against the address. At most two password checks run at once; others wait their turn.

A signed-in browser stays signed in until you sign it out or revoke it, until it is unused for 14 days, or until 90 days have passed. The session travels in a request header, never in a cookie. With sign-in set up, there is no other way in: no localhost exemption, no access link and no Google sign-in. A request from `127.0.0.1` gets no trust for its address, with sign-in or without: a browser needs its session either way. A session made without sign-in works only in a browser on the execution computer that connects directly or through an SSH tunnel, never through the gateway.

### When the app password stops working

If you revoke the app password at Google, or change the Google password (which revokes app passwords), Haskap cannot send codes. The next sign-in shows this after the email address and password are accepted, and before any code:

1. Paste a new Gmail app password.
2. Click **Send code**.
3. Enter the code.

The code still goes from the saved Gmail account to the owner's stored address, and Haskap saves the new app password only after the code is entered. A person who knows only the Haskap password cannot redirect the codes or change the mail settings. An installation that uses another mail service repairs it with `./setup.sh recover-owner`.

### Changing the password or the address

Go to **Settings > Access & devices**, where the owner's line has **Change email** and **Change password**:

* **Change password** needs the current password and a code emailed to the owner's address. Every other browser must then sign in again.
* **Change email** needs the current password, a code sent to the current address and a code sent to the new address. A person who has only the password cannot move the codes to another inbox.

## Recovery

Use recovery when you forgot the password, lost the mailbox, or the mail settings stopped working.

1. On the execution computer, make sure Haskap is running (`./setup.sh` starts it).
2. In the checkout, run `./setup.sh recover-owner`.
3. Open the recovery link it prints in a browser on the execution computer, or through an SSH tunnel.
4. Set a new password. Haskap emails a code to the owner's stored address. To move the owner to another address, enter the new address: the code goes there instead.
5. Enter the code.

The recovery link is valid for two hours. Recovery keeps the existing owner (it never makes another one) and signs every browser out.

`./setup.sh link` prints a new setup link while no owner with sign-in exists. When one exists, it prints the sign-in address instead. A Haskap without sign-in has nothing to recover: `./setup.sh recover-owner` makes the same link.

**Other mail services (experimental).** An installation that already sends codes through another service keeps using it: Outlook or Microsoft 365 (work or school), iCloud Mail, Fastmail, Zoho Mail, or another SMTP server. To repair or change these settings, open a recovery link and choose **Repair mail settings (advanced)**: the service, your address there, its credential (usually an app password), and the server, port and encryption. Haskap sends the first code with the new settings and saves them only after that code was sent. If the code cannot be sent, the old settings stay. Personal Outlook.com and Hotmail accounts cannot send this way: Microsoft accepts only its own OAuth sign-in for them.

An owner record made with Google sign-in in an earlier build is not supported: Haskap treats it as no owner, and `./setup.sh` sets up a new one.

## Signed-in browsers

**Settings > Access & devices > Signed-in browsers** lists every signed-in browser: **This browser** for the one you use, the browser and system it reported, when it signed in, when it was last active, and the address it was last used from.

* **Sign out** on a browser's line signs that browser out. It is refused on its next request.
* **Sign out everywhere** (shown when more than one browser is signed in) signs out all of them.

From a terminal on the execution computer, in the checkout:

```sh
.venv/bin/harness access sessions list
.venv/bin/harness access sessions revoke <device>
.venv/bin/harness access sessions revoke --all
```

A running Haskap applies a revocation from the terminal on the next request. `.venv/bin/harness ui --sign-out-browsers` signs out every browser before it starts.

To change how long a session lasts (at most 400 days; the idle time cannot be longer than the maximum age), run `harness access configure-sessions`, then restart Haskap:

```sh
.venv/bin/harness access configure-sessions --idle-days 7 --max-age-days 30
./setup.sh --restart
```

`.venv/bin/harness access status` shows the owner, the mail settings and the number of sessions, without secrets.

## What is protected

Without the owner's session, Haskap answers only these:

* the page and its static files, which hold no data;
* `/healthz`, which answers `{"ok": true}` and nothing else;
* the sign-in steps under `/api/auth/`; `/api/auth/status` says only whether an owner exists, whether it has sign-in and whether it can sign in;
* the setup page's routes under `/api/setup/`, only with a valid setup link and only from a browser on the execution computer.

Every other read, write, download and live update needs the session: runs, conversations, tasks, attachments, logs, evidence, troubleshooting reports, provider keys and sign-ins, GitHub, machines, the browser list and every setting. A sign-in that is waiting for its code is not a session. A request without a session gets `401 {"error": "Sign in to use Haskap.", "locked": true}`.

A write must also come from Haskap's own page. It must have a JSON body, and an `Origin` header, when it has one, must name this server. A write from another site, or from another port on `127.0.0.1`, is refused. Browsers send `Origin` with every write from another site.

Some actions also need a browser on the execution computer that connects directly (not through the gateway): starting Haskap without sign-in, enrolling the owner, recovery, turning browser access from other devices on or off, checking the gateway, making or revoking device certificates, and connecting a ChatGPT plan.

Through the HTTPS gateway, a browser also needs one of Haskap's device certificates before it reaches even the sign-in page ([remote.md](remote.md#device-certificates)).

## Where it is kept

The files are in `haskap-data/config/` in the checkout (`$HASKAP_HOME/config` when that is set). Each file is mode 0600 in a 0700 directory. The sandbox hides the folder from every agent.

| File | Contents |
|---|---|
| `access-owner.json` | The owner: a random id, the email address, when it was verified, and the password's scrypt hash; without sign-in, only the id and that it has none |
| `access-sessions.json` | The SHA-256 of each session id, with its browser label, times, last address and a hash of the owner it was made for |
| `access-sessions.writers.log` | One line per write of the sessions file: time, reason, number of sessions and the writing process. No session id or hash. The newest 64 KiB |
| `access-setup.json` | The SHA-256 of the current setup or recovery link, with its mode and expiry |
| `access-setup-draft.json` | What an unfinished setup page entered: the address and the password's hash, for up to seven days |
| `access-setup-open.html` | The page that opens the setup link in the browser `./setup.sh` starts. Removed when the setup page opens, a newer link is made or setup ends |
| `access.json` | The mail server settings and the session lifetimes. No secret |
| `smtp-password` | The Gmail app password (or another service's credential), read only to send a code |
| `install.json` | The port setup chose |
| `remote-access.json` | Whether browser access from other devices is on, and its address ([remote.md](remote.md#https-gateway)) |
| `gateway-ca.key`, `gateway-ca.crt` | The gateway authority's private key, and a copy of its certificate so that a lost `~/haskap-gateway/` gets the same authority back ([remote.md](remote.md#on-the-other-device)) |
| `device-ca.key`, `device-ca.crt` | The device certificate authority's private key and certificate ([remote.md](remote.md#device-certificates)) |
| `device-check.key`, `device-check.crt` | Haskap's own certificate for **Check the gateway** |
| `device-certs.json` | Each device certificate: its name, certificate (public), fingerprint, when it was made, expires, was last seen and was revoked. No key or password |

Codes and sign-ins in progress exist only in the memory of the running Haskap, as keyed hashes. Haskap does not write a password, mail credential, code, session id or setup token to a log, a request URL or a command line.

The demo (`make demo-empty`) and `make dev` send no email: the code arrives in a simulated mailbox page whose address the command prints.
