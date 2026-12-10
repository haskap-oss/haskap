# Remote access

The **execution computer** is the computer that runs Haskap. All work happens there: conversations, runs, model requests, tools, the sandbox and the records. **Another device** needs only a browser. Closing that browser does not stop work on the execution computer, and opening the page again shows the same conversations, runs and results. Work runs only while the execution computer is on.

Haskap listens only on `127.0.0.1` on the execution computer. Another device reaches it through one way only: an [HTTPS gateway](#https-gateway) that Haskap starts on the execution computer. Every browser signs in as the owner there too: email address and password, then a code emailed to the owner ([access.md](access.md#signing-in)). The gateway also lets in only a device with one of Haskap's [device certificates](#device-certificates).

[Machines](#machines) in **Settings > Machines** are a different thing: other computers a step can run on.

## HTTPS gateway

The gateway runs on the execution computer in Docker (Caddy). It accepts HTTPS from other devices on your local network and forwards each request to Haskap on `127.0.0.1`. Browser access stays off until you turn it on.

Requirements:

* Haskap running on the execution computer, not in the Windows or Mac desktop app (their backend is not reachable from the network).
* Docker on the execution computer, usable without sudo.
* The other device on the same network (a network that lets its devices reach each other: some guest, campus and office Wi-Fi does not), or, away from home, on a VPN with this computer ([From anywhere](#from-anywhere)).

This setup never exposes the gateway to the internet. From anywhere goes through a VPN.

### Turning it on

Everything is in **Settings > Access & devices**, in a browser on the execution computer.

1. Under **Open Haskap from another device**, click **Turn on**. One press turns browser access on at this computer's private address on port 8443 (for example `https://192.168.1.20:8443`; **Change address** picks another), writes the gateway's files to `~/haskap-gateway/` (the `Caddyfile`, `client-ca.pem` and `devices.pem`), starts the gateway's container (`haskap-gateway`, restarted by Docker after a reboot; the first start downloads the `caddy:2` image), copies its root certificate and checks that it answers. If any of that fails, the card says why.
2. Under **Devices**, click **Add a device**, say what it is (**iPhone or iPad**, **Android** or **Computer**; it is named after that, and you can change the name), and click **Make its file**. The pop-up then lists the steps: download the one file and open it on the device, enter the file's password (shown only this once), trust the gateway, and the address to open.
3. Install the file on the device (see [On the other device](#on-the-other-device)) and open the address the card shows.

If this computer's firewall (ufw) is on, the card shows the command that lets other devices reach port 8443 (`sudo ufw allow 8443/tcp`). If the computer's private address changes, the card shows the new one with **Use it**. **Turn off** turns browser access off and stops the gateway's container. Haskap replaces a saved Caddyfile only when nobody edited it after Haskap wrote it; an edited one is kept and used.

The equivalent `docker run` command, for reference:

```sh
docker run -d --name haskap-gateway --restart unless-stopped --network host -v ~/haskap-gateway:/etc/caddy:ro -v haskap_caddy_data:/data -v haskap_caddy_config:/config caddy:2
```

The generated gateway:

* serves HTTPS with certificates Caddy signs with Haskap's gateway authority (`tls internal`, with that authority as its root);
* requires a device certificate in the TLS handshake: one signed by Haskap's device certificate authority (`client-ca.pem`) and on the list of device certificates (`devices.pem`);
* refuses connections from outside private network ranges;
* forwards to `127.0.0.1:<port>`, and sets `X-Forwarded-For` to the address the browser connected from, replacing any value the browser sent;
* tells Haskap which device certificate the browser showed (`X-Haskap-Client-Cert`, the certificate's SHA-256 fingerprint). Haskap refuses a request through the gateway without an active device certificate, so a revoked certificate is refused even before the gateway restarts;
* checks `/healthz` every 10 seconds. A check fails when Haskap does not answer it in 5 seconds. One slow answer from a busy Haskap does not stop access: the gateway shows Haskap as stopped at the second failed check since Haskap last became available. One good check makes it available again;
* answers "Haskap is not responding on the execution computer" when Haskap is not running;
* keeps no access log.

To use a reverse proxy you already run instead, forward the address to `http://127.0.0.1:<port>`, keep the `Host` header, and set `X-Forwarded-Proto`. Set `X-Forwarded-For` to the browser's address, overwriting any value the browser sent: the sign-in limits use its last entry. Require a client certificate that chains to `client-ca.pem` and is one of those in `devices.pem` (both in `~/haskap-gateway/`; Haskap rewrites them when a certificate is made or revoked, and your proxy must then reload them), and set `X-Haskap-Client-Cert` to the certificate's SHA-256 fingerprint in lowercase hex, overwriting any value the browser sent. Without that header Haskap refuses every request through the proxy.

### From anywhere

Away from home, a device reaches Haskap through a VPN that this computer and the device are both on. The gateway is never opened to the internet: the VPN carries the device to the gateway, where its certificate and the sign-in still apply.

Under **Open Haskap from another device**, the **From anywhere** row shows only what fits this computer:

* **A VPN this computer is already on** (Tailscale, ZeroTier, WireGuard, Nebula, found by their network interfaces): click **Turn on**. The gateway then also answers at this computer's address on that VPN, shown with **Copy**; a device on the same VPN opens it. Haskap sets up no account and depends on none of these services. If the computer's VPN address changes, the row offers **Use it**.
* **No VPN:** click **Set it up**. Haskap runs WireGuard in a container (`haskap-vpn`, the `lscr.io/linuxserver/wireguard` image pinned by digest, on the host's network with `NET_ADMIN` only), on UDP port 51820, at `10.77.0.1`. Each device then added with **Add a device** also gets a QR code for the WireGuard app (shown once; its private key is kept nowhere). A device's tunnel carries only Haskap (`AllowedIPs = 10.77.0.1/32`), and the server allows each device only its own address. Revoking the device removes its tunnel.

Haskap's WireGuard needs the router to send UDP port 51820 to this computer; until it does, the row says **Almost done**. **Let them in** asks the router over UPnP and takes the public address it reports; without UPnP, **Do it by hand** shows the port to forward and a field for the home's public address (or a name for it). If the router's own public address is private or in `100.64.0.0/10`, the internet provider shares one address between customers (carrier-grade NAT), and nothing outside can reach the home: use a VPN service instead, or a server of your own that relays. Wi-Fi you do not control (a campus or office network) cannot forward ports either. If ufw is on, the card's firewall command also allows `51820/udp`.

The gateway's certificate names every address it answers at; Haskap makes it again when the addresses change and well before it ends (it lasts 397 days), and restarts the gateway.

### On the other device

The device's one file holds its own certificate and the certificate of Haskap's gateway authority, so the device both proves it is yours and trusts the gateway's HTTPS. That authority may vouch only for private network addresses and local names (`.local`, `.lan`, `.home.arpa`, `.internal`, `.home`; its X.509 name constraints): even with its key, no one could pass for a public site to the device. Its key is `gateway-ca.key` in `~/haskap-gateway/` (0600); Caddy signs the gateway's certificates with it.

* **iPhone or iPad:** the file is a configuration profile. Open it, then in **Settings** tap **Profile Downloaded**, **Install**, and enter the password. Then turn on **Haskap gateway** under **Settings > General > About > Certificate Trust Settings**.
* **Android:** **Settings > Security > Encryption & credentials > Install a certificate > VPN & app user certificate** (the names vary by maker), pick the file and enter the password. Open the address in Chrome.
* **Computer:** open the file and import it with the password. On a Mac, also set **Haskap gateway** to **Always Trust** in Keychain Access; in Firefox, import it under **Settings > Privacy & Security > Certificates**.

Then open the address. When the browser asks which certificate to use, choose the device's. Sign in with the owner's email address and password, then the emailed code.

If the browser shows a certificate warning for the address, do not continue past it: the device does not trust the gateway yet, or another server is answering, and a sign-in code or a provider key sent past it could go to that server.

Installing these files on a real phone or computer was not tested; the files were checked with OpenSSL and Python's `cryptography`, and the gateway with curl against Caddy 2.11.

The page shows times in the device's own time zone, also in Haskap's sentences (for example a usage limit's reset time): the page sends its time zone with each request.

A trusted root can vouch for any site name, not only the execution computer's. Remove a device's certificates from it when you stop using browser access there. Deleting the gateway's data volume makes a new authority, and every device then needs the new root. Importing the root into a real system or browser store was not tested.

### Device certificates

The gateway asks every browser for a client certificate during the TLS handshake (mutual TLS) and accepts only one of Haskap's device certificates. Someone who finds the gateway's address but has no certificate cannot reach even the sign-in page. The sign-in still applies on top: a device certificate opens the sign-in page, not Haskap.

**Settings > Access & devices > Devices** lists every device certificate: its name, when it expires, and when the device last came through the gateway. **Add a device** makes one ([Turning it on](#turning-it-on)); the password is shown only once, and Haskap keeps neither it nor the device's key. Delete the file wherever you copied it once it is installed: whoever has the file and its password can reach the sign-in page.

From a terminal on the execution computer, in the checkout:

```sh
.venv/bin/harness access certs list
.venv/bin/harness access certs make "Alex's phone" --out alex-phone.p12
.venv/bin/harness access certs revoke <id>
```

`certs make` writes the file with mode 0600 (never over an existing file) and prints the password once. Add `--legacy` for the older encryption.

**Revoke** on a certificate's line (or `certs revoke`) takes effect at once: Haskap refuses that certificate on the next request through the gateway, rewrites `devices.pem` and restarts the gateway's container (`docker restart haskap-gateway`), so the gateway refuses it in the TLS handshake too. The revocation is kept in the list with its time. If Haskap cannot restart the gateway (no Docker, or a gateway you run yourself), the page says so; restart it yourself.

How it is made:

* Haskap's device certificate authority is separate from Caddy's server authority. It is made the first time a certificate is needed. Its private key is `device-ca.key` in Haskap's settings folder (mode 0600, hidden from every agent); it is never served, logged or put in a `.p12` file, and devices are not asked to trust it.
* Each device gets an EC P-256 key and a certificate for client authentication only, valid for two years. The `.p12` file holds that key and certificate, not the authority.
* The `.p12` file is encrypted with AES-256-CBC, a PBKDF2-HMAC-SHA256 key and an HMAC-SHA256 integrity check, which iOS 18, macOS 15, Android, Windows 10 and 11 and current Linux browsers open. Apple devices before iOS 18 and macOS 15 open only the older form (3-key TripleDES with a SHA-1 integrity check), so an iPhone or iPad's file always uses it. The password is random (about 99 bits), so the older form's weaker key derivation still cannot be guessed.
* Caddy pins each device's certificate (its `leaf` verifier on `devices.pem`) on top of checking that it chains to `client-ca.pem` ([Caddy's `client_auth`](https://caddyserver.com/docs/caddyfile/directives/tls#client_auth)). A browser sends no server name for an IP address, so the generated file sets `default_sni` to the address's host: a handshake without a name gets the same client certificate check, and one for any other name finds no certificate and fails. For an IP address it also turns off Caddy's `strict_sni_host`, which would otherwise answer every request with 421; every handshake that succeeds has passed the client certificate check either way. Caddy has no certificate revocation list, so revoking takes a certificate off the pinned list and restarts the gateway. Haskap's own check certificate (`device-check.crt`, its key beside the authority's) is always on the list, for the check **Turn on** makes.
* A certificate that expires stops working by itself. Make a new one for the device.
* Deleting `device-ca.key` makes a new authority the next time a certificate is made: every earlier certificate is then recorded as revoked, and each device needs a new one.

Importing a `.p12` file on a real phone or into a real system store was not tested; the files were checked with OpenSSL and Python's `cryptography`, and the gateway with curl against Caddy 2.11.

### Limits

* Only a browser on the execution computer that connects directly can turn browser access on or off and make or revoke device certificates.
* The setup link and the recovery link do not work through the gateway. Open them on the execution computer; on a computer without a screen, through an SSH tunnel (`ssh -N -L 8765:127.0.0.1:8765 you@execution-computer`, then open the link as printed, with the same port on both sides).
* A provider key can be entered from another device only when the gateway reports that the browser connected over HTTPS (in the `X-Forwarded-Proto` header).
* A ChatGPT plan must be connected from a browser on the execution computer: OpenAI sends the browser back to `127.0.0.1`. Once connected, runs started from any device can use it ([providers.md](../models/providers.md#openai)).
* When the execution computer is off or off the network, other devices get a connection error. A status page that stays up needs a gateway on another computer that is always on.

The gateway and Haskap's WireGuard were tested on one computer, with a stand-in device in a container; reaching them over the internet through a real router was not tested.

## Machines

Steps can also run on other computers, each step in an Incus instance there,
reached over SSH with your own SSH agent. Haskap keeps no private key. See
[machines.md](../guides/machines.md). Haskap does not use git over SSH: it clones from
and pushes to GitHub over HTTPS with the connected GitHub token.

## Revoking a browser

Any signed-in browser can sign out the others in **Settings > Access & devices > Signed-in browsers** ([access.md](access.md#signed-in-browsers)). A browser signed out there is refused on its next request. To keep a lost device out of the gateway altogether, revoke its certificate under **Devices** on the execution computer ([Device certificates](#device-certificates)). Turning **Open Haskap from another device** off on the execution computer stops Haskap from accepting the gateway's address at all.

| What happened | What the other device sees |
|---|---|
| Haskap stopped, gateway still running | The gateway's message, "Haskap is not responding on the execution computer". The page reconnects when Haskap is back. |
| The execution computer is off or off the network | A connection error from the browser. |
| The browser was signed out | The sign-in screen. |
| The device's certificate was revoked, or it has none | A connection error from the browser: the gateway refuses the TLS handshake. |
