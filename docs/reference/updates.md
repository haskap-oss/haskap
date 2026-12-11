# Updates

Haskap checks for a newer version and shows an **Update** button in the sidebar when one is
out, as Claude Code does. **Settings, System, Software update** shows the installed version and
has **Check for updates**.

## How the desktop app updates

The app asks GitHub for the releases of `haskap-oss/Haskap` a little after it starts and then
every 6 hours. Nothing is downloaded until you choose **Update**. Set `HASKAP_UPDATE_CHECK=0`
to turn the check off.

A release is offered only when it carries a manifest, `haskap-update.json`, signed with
Haskap's release key. The app holds the public half of that key
(`desktop/electron/updater.cjs`). The signed manifest names the version and each package's
SHA-256 and size. The app refuses an update when:

- the signature is missing or not made by a pinned key;
- the manifest is for another product or repository;
- its version differs from the release's tag;
- its version is not newer than the installed one (no downgrades or replays);
- the downloaded package's size or hash differs from the manifest.

A release without a valid signature is not shown at all, so someone who took over the GitHub
account still could not get an update installed, or advertised, through the app. Downloads come
only over HTTPS from GitHub's own hosts.

What happens after the checks depends on how Haskap was installed:

| Installation | What Update does |
| --- | --- |
| AppImage (Linux) | Replaces the AppImage file in place and restarts. |
| `.deb` (Linux) | Downloads and verifies the package, then opens it in your software installer (installing a `.deb` needs root, which the app never asks for). The `sudo apt install` command is shown too. |
| Mac app | Unpacks the new app beside the current one and checks its bundle id, version and `codesign --verify --deep --strict`. It then swaps the two apps by renaming them and restarts. No password, `sudo` or helper is needed, as long as you can write to the folder the app is in (`/Applications` for an admin account). |
| Windows | Runs the verified per-user installer silently. It restarts Haskap; no administrator is needed. |

The backend stops before the new version is put in place. Your data is kept.

## Source installations

A checkout run with `./setup.sh` asks GitHub at most every 12 hours. When a newer release
exists, the **Update** button shows the command to run in the checkout:

```bash
git pull --ff-only && ./setup.sh
```

## Publishing a release that installed apps can update to

1. Build the packages (`npm run dist` in `desktop/electron` on each system).
2. Sign them on the machine that holds the release key:

   ```bash
   node desktop/electron/sign_update.cjs --key /path/to/haskap-update-signing-key.pem \
     --version 0.8.0-alpha.1 dist/Haskap-0.8.0-alpha.1-*
   ```

   This writes `haskap-update.json` and `haskap-update.json.sig` beside the packages. It
   refuses any package whose name does not carry the version, system and architecture, and any
   key the app does not pin.
3. Upload both files with the packages to the GitHub release tagged `v<version>`.

The manifest covers every package in one file, so sign them all in one run, after every
system's build is done. To rotate the key, add the new public key to `PUBLIC_KEYS` one release
before signing with it, and remove the old key a release later.
