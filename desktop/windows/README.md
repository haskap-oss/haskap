# Windows desktop backend

The Windows app runs Haskap natively by default: a local API process
(`desktop/native-windows/runtime/launcher.py`, started by
`desktop/electron/local_backend.cjs`) on the installer's own Python, with agents in
Windows' AppContainer and job object sandbox (`harness/runtime/windows_sandbox.py`). No
Docker, WSL or VM is needed ([docs/install/windows.md](../../docs/install/windows.md#the-desktop-app)).

The opt-in Docker backend (`HASKAP_DESKTOP_BACKEND=docker`) runs Haskap's Linux backend in
the person's local Docker Linux engine (or Haskap's managed Windows VM), never with host
files exposed. It and the installer configuration live here:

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
- The installer carries its own Python for the native backend, the Docker launcher and the
  removal helper: `stage_runtime.py --windows-runtime win32-x64|win32-arm64` stages the
  interpreter pinned in `config/toolchains.yaml` (`python_runtime`; the x64 build for both,
  since four locked packages have no Windows on Arm wheel), checked by sha256, with
  `requirements.lock` installed by the pinned uv (wheels only, every hash checked), its
  bytecode compiled checked by hash, and a per-file `RUNTIME-MANIFEST.json`, packaged at
  `resources/runtime`. The packing hook (`after_pack.cjs`) checks it against the manifest and
  compiles Haskap's source with it before the removal inventory is written. It is always run
  with `-B` so the installed payload stays as packed (the NSIS removal inventory refuses added
  files); removal runs a private temporary copy so the installation folder is not locked.
- If Docker Desktop is installed but stopped, the launcher starts it on a deliberate Start
  or Rebuild and waits up to five minutes for the engine; if it is not installed, the
  person sees install steps instead of a Docker pipe error.

Tests: `tests/windows_backend/` (image pinning, architecture checks, stale-image
refusals). CI builds the image on the Linux runners of `desktop-build.yml` and
runs the security suite inside it in `security-arm64.yml`.
