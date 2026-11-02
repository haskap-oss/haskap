# Remote access

The **execution computer** is the computer that runs Haskap. All work happens there: conversations, runs, model requests, tools, the sandbox and the records. **Another device** needs only a browser. Closing that browser does not stop work on the execution computer, and opening the page again shows the same conversations, runs and results. Work runs only while the execution computer is on.

Haskap listens only on `127.0.0.1` on the execution computer. Another device reaches it in one of two ways:

* an [SSH tunnel](#ssh-tunnel) (supported);
* an [HTTPS gateway](#https-gateway) on the execution computer (experimental).

Either way, every browser signs in as the owner: email address and password, then a code emailed to the owner ([access.md](access.md#signing-in)). A request that arrives over loopback from the tunnel or the gateway gets no trust for that.

[SSH hosts](#ssh-hosts) in **Settings → Compute → SSH connections** are a different thing: they register other computers and check them. Declared measurement work can execute on them through **Settings → Compute** ([compute.md](compute.md)); ordinary conversations and their runs still execute on the execution computer.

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
2. Under **Browser access from another device**, enter the exact address other devices will open, with the port when it is not 443 (for example `https://haskap.example.com:8443`). The page suggests addresses from the computer's network name and private addresses.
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
* forwards to `127.0.0.1:<port>`;
* checks `/healthz` every 10 seconds. A check fails when Haskap does not answer it in 5 seconds. One slow answer from a busy Haskap does not stop access: the gateway shows Haskap as stopped at the second failed check since Haskap last became available. One good check makes it available again;
* answers "Haskap is not responding on the execution computer" when Haskap is not running;
* keeps no access log.

To use a reverse proxy you already run instead, forward the address to `http://127.0.0.1:<port>`, keep the `Host` header, and set `X-Forwarded-For` and `X-Forwarded-Proto`.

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
* A ChatGPT plan must be connected from a browser on the execution computer: OpenAI sends the browser back to `127.0.0.1`. Once connected, runs started from any device can use it ([providers.md](providers.md#openai)).
* When the execution computer is off or off the network, other devices get a connection error. A status page that stays up needs a gateway on another computer that is always on.

The gateway and the SSH tunnel were tested on a local network only; no internet-facing setup was tested.

## SSH hosts

Registering SSH hosts is experimental. **Settings → Compute → SSH connections** registers other computers, pins their host keys and tests the connection. Ordinary runs execute on the execution computer. A declared measurement command can run on a saved SSH host through **Settings → Compute**, with isolated inputs/outputs and run-bound results ([compute.md](compute.md)).

Haskap does not use git over SSH either: it clones from and pushes to GitHub over HTTPS with the connected GitHub token, and the target repository is a local folder.

Only a browser on the execution computer that connects directly can add, trust, rescan or remove a host. **Test connection** works from any signed-in browser.

The execution computer needs the OpenSSH client (`ssh`, `ssh-keygen`, `ssh-keyscan`). `./setup.sh` does not install it. Without it, adding or testing a host shows a message that names the package to install.

### Register a host

1. Go to **Settings → Compute → SSH connections**. Under **Add an SSH connection**, enter a name, the host name or IPv4 address, the port, the user (a lowercase name), and the path of the private key file on the execution computer.
2. Click **Add and scan its keys**. Haskap scans the host's keys and shows their fingerprints. Nothing is trusted yet.
3. On the host, show its key fingerprint, for example with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, and compare.
4. Select the fingerprints that match and click **Trust the checked keys**.
5. Click **Test connection**.

The key file must:

* be a private key without a passphrase (the test runs without a prompt), kept for this purpose;
* be under your home directory, which the sandbox replaces with an empty one;
* not be inside the checkout, the data folder, the managed clones, the target repository, or the working copies, worktrees, runs and snapshots wherever the configuration places them, because agents can read those;
* have no permissions for the group or other users (`chmod 600`).

Haskap never copies or shows the key. It keeps only the path, and `ssh` uses the file where it is. Haskap checks the file when you add the host, and again before every **Test connection** and every rescan: its place, its mode, that it is a private key, and that it has no passphrase. A key file that fails then, or that `ssh` cannot use, shows **Key file unusable**, and nothing connects.

### Test and pinned keys

**Test connection** connects with strict host-key checking against Haskap's own known-hosts file and nothing else. It reports which programs the host has (bubblewrap, git, Python 3, Google Chrome, Playwright, Docker, Node), whether a Haskap run is working there, and when the host last answered. A host that does not answer reads as unreachable; the page cannot tell an unreachable host from one that is off. A test uses no SSH configuration file and no SSH agent, only the key file you gave, and never asks for input. It waits at most 30 seconds. After a test, the connection stays open for 5 seconds for the next test. It ends when Haskap stops, when the host is removed or its key is replaced, and within about 9 seconds when the host stops answering. Its socket is in a private folder (mode 0700) that agents cannot see: an agent in a run cannot use that connection, reach the host's SSH port through Haskap, or read the key file. A host operation has no Stop control; each one ends within its time limit.

A changed host key stops the connection, and nothing is sent. To accept a new key, click **Scan its keys again**, compare the new fingerprint on the host, and click **Replace the pinned key**. **Remove** deletes the host and closes its shared connection.

## Revoking a browser

Any signed-in browser can sign out the others in **Settings > Access & devices > Signed-in browsers** ([access.md](access.md#signed-in-browsers)). A revoked browser is refused on its next request. Clicking **Turn off browser access** on the execution computer stops Haskap from accepting the gateway's address at all.

| What happened | What the other device sees |
|---|---|
| Haskap stopped, gateway still running | The gateway's message, "Haskap is not responding on the execution computer". The page reconnects when Haskap is back. |
| The execution computer is off or off the network | A connection error from the browser. |
| The browser was revoked | The sign-in screen. |
