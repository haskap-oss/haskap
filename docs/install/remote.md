# Remote access

The **execution computer** is the computer that runs Haskap. All work happens there: conversations, runs, model requests, tools, the sandbox and the records. **Another device** needs only a browser. Closing that browser does not stop work on the execution computer, and opening the page again shows the same conversations, runs and results. Work runs only while the execution computer is on.

Haskap listens only on `127.0.0.1` on the execution computer. Another device reaches it in one of two ways:

* an [SSH tunnel](#ssh-tunnel) (supported);
* an [HTTPS gateway](#https-gateway) on the execution computer (experimental).

Either way, every browser signs in as the owner: email address and password, then a code emailed to the owner ([access.md](access.md#signing-in)). A request that arrives over loopback from the tunnel or the gateway gets no trust for that.

[Machines](#machines) in **Settings > Machines** are a different thing: other computers a step can run on.

## SSH tunnel

A computer that can sign in to the execution computer over SSH needs no gateway.

1. Find the port Haskap uses: `./setup.sh status` on the execution computer shows it (8765 unless setup chose another).
2. On the other computer, open the tunnel. Use the same port number on both sides:

   ```sh
   ssh -N -L 8765:127.0.0.1:8765 you@execution-computer
   ```

3. On the other computer, open `http://127.0.0.1:8765`.
4. Sign in with the owner's email address and password, then the emailed code.

If the local port differs from Haskap's port, the page refuses sign-in and every change ("cross-site request from port ..."). The setup link and the recovery link also work through the tunnel ([access.md](access.md#first-run)).

If the tunnel drops, work on the execution computer continues. Open the tunnel again: the page reconnects, and nothing is started or repeated.

## HTTPS gateway

Browser access through an HTTPS gateway is experimental. A gateway on the execution computer accepts HTTPS from other devices on your local network and forwards each request to Haskap on `127.0.0.1`. Browser access stays off until you turn it on.

Requirements:

* Haskap set up and running on the execution computer (`./setup.sh`).
* Docker on the execution computer, for the Caddy gateway (or a reverse proxy you already run).
* An address that other devices can reach the execution computer at: its network name (for example `https://<hostname>.local:8443`) or its private address, on one TCP port.

This setup does not expose the execution computer to the internet. That needs a certificate from a public authority and port forwarding, which Haskap does not set up.

### On the execution computer

1. Open Haskap in a browser on the execution computer. Go to **Settings > Access & devices**.
2. Under **Open Haskap from another device**, enter the exact address other devices will open, with the port when it is not 443 (for example `https://haskap.example.com:8443`). The page suggests addresses from the computer's network name and private addresses.
3. Click **Turn on browser access**.
4. Under **HTTPS gateway on the execution computer**, click **Save it there** (or save the Caddyfile the page shows as `~/haskap-gateway/Caddyfile`), then run the `docker run` command the page shows.
   Haskap replaces a saved Caddyfile only when nobody edited it after Haskap wrote it. If you edited it, Haskap keeps your file and tells you; copy the changes you want into it by hand, then run `docker restart haskap-gateway`.
5. Copy the gateway's root certificate and note its fingerprint:

   ```sh
   docker cp haskap-gateway:/data/caddy/pki/authorities/local/root.crt ./haskap-root.crt
   openssl x509 -in haskap-root.crt -noout -fingerprint -sha256
   ```

6. Click **Check the gateway**.

The generated gateway:

* serves HTTPS with Caddy's own local certificate authority (`tls internal`);
* refuses connections from outside private network ranges;
* forwards to `127.0.0.1:<port>`, and sets `X-Forwarded-For` to the address the browser connected from, replacing any value the browser sent;
* checks `/healthz` every 10 seconds. A check fails when Haskap does not answer it in 5 seconds. One slow answer from a busy Haskap does not stop access: the gateway shows Haskap as stopped at the second failed check since Haskap last became available. One good check makes it available again;
* answers "Haskap is not responding on the execution computer" when Haskap is not running;
* keeps no access log.

To use a reverse proxy you already run instead, forward the address to `http://127.0.0.1:<port>`, keep the `Host` header, and set `X-Forwarded-Proto`. Set `X-Forwarded-For` to the browser's address, overwriting any value the browser sent: the sign-in limits use its last entry.

### On the other device

No browser trusts Caddy's local certificate authority by default. Until the device trusts it, the browser shows a certificate warning for the address. Do not continue past the warning: it is the only sign that another server is answering, and a sign-in code or a provider key sent past it could go to that server.

1. Copy `haskap-root.crt` to the device.
2. Compare its fingerprint (`openssl x509 -in haskap-root.crt -noout -fingerprint -sha256`) with the one from the execution computer, read through another channel than the file itself.
3. Import `haskap-root.crt` as a trusted root certificate authority in the device's certificate store. Firefox keeps its own store.
4. Open the address. If a certificate warning appears, stop and compare the fingerprints again.
5. Sign in with the owner's email address and password, then the emailed code.

The page shows times in the device's own time zone, also in Haskap's sentences (for example a usage limit's reset time): the page sends its time zone with each request.

A trusted root can vouch for any site name, not only the execution computer's. Keep `haskap-root.crt` to the devices you set up, and remove it from a device when you stop using browser access. Deleting the gateway's data volume makes a new authority, and every device then needs the new root. Importing the root into a real system or browser store was not tested.

### Limits

* Only a browser on the execution computer that connects directly can turn browser access on or off and check the gateway.
* The setup link and the recovery link do not work through the gateway. Use the execution computer or an SSH tunnel.
* A provider key can be entered from another device only when the gateway reports that the browser connected over HTTPS (in the `X-Forwarded-Proto` header).
* A ChatGPT plan must be connected from a browser on the execution computer: OpenAI sends the browser back to `127.0.0.1`. Once connected, runs started from any device can use it ([providers.md](../models/providers.md#openai)).
* When the execution computer is off or off the network, other devices get a connection error. A status page that stays up needs a gateway on another computer that is always on.

The gateway and the SSH tunnel were tested on a local network only; no internet-facing setup was tested.

## Machines

Steps can also run on other computers, each step in an Incus instance there,
reached over SSH with your own SSH agent. Haskap keeps no private key. See
[machines.md](../guides/machines.md). Haskap does not use git over SSH: it clones from
and pushes to GitHub over HTTPS with the connected GitHub token.

## Revoking a browser

Any signed-in browser can sign out the others in **Settings > Access & devices > Signed-in browsers** ([access.md](access.md#signed-in-browsers)). A browser signed out there is refused on its next request. Turning **Open Haskap from another device** off on the execution computer stops Haskap from accepting the gateway's address at all.

| What happened | What the other device sees |
|---|---|
| Haskap stopped, gateway still running | The gateway's message, "Haskap is not responding on the execution computer". The page reconnects when Haskap is back. |
| The execution computer is off or off the network | A connection error from the browser. |
| The browser was signed out | The sign-in screen. |
