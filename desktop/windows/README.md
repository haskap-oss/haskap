# Windows desktop backend

Windows runs Haskap's Linux backend in the person's local Docker Linux engine (or
Haskap's managed Windows VM), never with host files exposed. Everything
Windows-specific about that lives here:

- `backend/desktop.py` — the engine manager: builds the image at the engine's own
  architecture, starts and verifies the container, publishes only on loopback, and
  refuses altered or stale containers. In the packaged app it is staged at
  `<package-root>/scripts/desktop.py` (see `desktop/electron/stage_runtime.py`),
  and refuses to run from anywhere else.
- `backend/Dockerfile` — the digest-pinned, multi-architecture Ubuntu image the
  backend runs in. Staged at `desktop/Dockerfile`; the entrypoint is baked into
  the image at `/opt/haskap/desktop/entrypoint.py`.
- `backend/entrypoint.py` — the container's entrypoint (run, health, sign-in).
  Staged at `desktop/entrypoint.py`.
- `installer.json` — the NSIS installer configuration (with `icon.ico`).
  `desktop/electron/build.cjs` merges it into a complete electron-builder
  configuration at build time; the shared `package.json` carries no Windows
  packaging.
- Host-side adapters (Python discovery, the sign-in console script) live in
  `desktop/electron/backends/windows.cjs`.
- The installer carries its own Python for the launcher and the removal helper:
  `stage_runtime.py --windows-runtime win32-x64|win32-arm64` stages the interpreter pinned
  in `config/toolchains.yaml` (`python_runtime`), checked by sha256, with a per-file
  `RUNTIME-MANIFEST.json`, packaged at `resources/runtime/python`. It is always run with
  `-B` so the installed payload stays as packed (the NSIS removal inventory refuses added
  files); removal runs a private temporary copy so the installation folder is not locked.
- If Docker Desktop is installed but stopped, the launcher starts it on a deliberate Start
  or Rebuild and waits up to five minutes for the engine; if it is not installed, the
  person sees install steps instead of a Docker pipe error.

Tests: `tests/windows_backend/` (image pinning, architecture checks, stale-image
refusals). CI builds the image on the Linux runners of `desktop-build.yml` and
runs the security suite inside it in `security-arm64.yml`.
