# Legacy AppKit/VM Mac app

The current requested Mac build uses Electron with the exact Linux interface
and no VM. Use the [current Mac Electron guide](macos-electron.md). This page
documents the retained older AppKit/WebKit host and its separate VM workflow.

`Haskap-Mac.app.zip` contains **Haskap.app**, a native macOS application with its own Dock icon and WebKit window. Drag the app to Applications and open it there. This is a local build artifact unless a release download is explicitly linked alongside it; the repository's source ZIP is a different package.

The app is ad-hoc signed for local execution. It is **not Developer ID signed or notarized**. macOS may block a downloaded build. After trying to open it, use System Settings → Privacy & Security → Open Anyway, then confirm you trust this build. Do not disable Gatekeeper globally. The app requires macOS 12 or later. The default source build includes Apple Silicon and Intel executables; an `--arch arm64` build supports Apple Silicon only. Check the download’s `BUILD-INFO.json` for its actual architectures. This is Haskap 0.2.0 alpha source; the bundle uses macOS’s numeric 0.2.0 version field.

## First start

1. Install [Homebrew](https://brew.sh/) if it is not already installed.
2. Open Haskap.app. If prerequisites are missing, click **Copy install command**, paste it into Terminal and run:
   ```bash
   brew install lima python
   ```
3. Return to Haskap and click **Start Haskap**. The app does not install these tools automatically. It creates Haskap's private Linux VM and builds the execution backend on first start. Use **Runtime → Startup Log** to follow progress.
4. When ready, the real Haskap interface opens inside the app. Finish owner setup and configure your model providers. No browser URL needs to be copied.

The download does not include a preinstalled Linux image, Python environment or model credentials. First setup requires internet access and can take a long time. The Linux VM runs at the Mac's own architecture (aarch64 on Apple Silicon, x86-64 on Intel) with Lima's `vz` type, which uses Apple's Virtualization.framework, so there is no CPU emulation. Agents still run in Linux, not natively on macOS. ARM64 Linux support is new and has not been verified end to end. A VM from an earlier version that emulated x86-64 with QEMU is refused, with instructions to move it aside or delete it; it cannot be converted. Startup errors are shown in the app rather than presented as a working backend.

Haskap's data lives in its existing private Lima area at `~/Library/Application Support/Haskap/lima`. Mac folders, the SSH agent and the host Docker socket are not shared into it. Repositories must be cloned inside Haskap. Nothing starts at login or until you click **Start Haskap**. Choose **Runtime → Stop Backend and VM…** to release VM memory; the app asks before interrupting active work. Quitting while the VM is running offers **Stop VM and quit**, **Leave running and quit**, or **Cancel**. Stopping preserves the data volume. Do not delete the VM to stop it.

The native host preserves the upstream owner sign-in, same-origin, review and Git approval behavior. Setup grants are passed directly into the embedded window and redacted from its visible startup log. External provider/documentation links can open your normal browser; the Haskap workspace itself stays in its app window.

## Compact resource defaults

New fallback VMs use **4 virtual CPUs, 4 GiB RAM and a sparse 32 GiB disk**. The disk limit is a maximum; allocation grows as data is written. Existing larger disks are never shrunk. CPU and memory can be changed while a VM is stopped; disk data must not be reduced to fit the new default. A stopped VM consumes no guest CPU or RAM.

The full setup remains the default. For a smaller first install, explicitly select **Lightweight setup** before starting or rebuilding; it skips optional toolchains, browser, CAD and document tools, so those workflows need a later full rebuild. Heavy builds, browser/CAD workloads and local models may require more than 4 GiB. These caps are an initial footprint, not a promise that every workload fits.

## Update an existing Mac backend

A prior ZIP installation can leave an older backend image in the private VM. The app checks its bundled source fingerprint against the image before starting; a mismatch is refused without stopping or replacing an existing run. Finish all active runs, choose **Runtime → Rebuild Backend…**, and explicitly confirm **Stop and rebuild**. This stops the old backend, builds the source and UI bundled in this app, and starts it again. The VM data volume is preserved. Normal startup never silently replaces a running backend.

## Build from source

On macOS, install Apple's Command Line Tools if needed (`xcode-select --install`), then run from the checkout:

```bash
python3 scripts/build_macos_app.py --out /path/to/new/output-folder
```

The output folder must not already contain `Haskap.app`. The builder uses the installed Swift compiler, macOS WebKit/AppKit, standard ICNS encoding and the existing Haskap icon. By default it makes a universal `.app`, its ZIP, SHA-256 checksum and `BUILD-INFO.json`; add `--arch arm64` for an Apple Silicon-only build. It includes the current working tree's tracked/nonignored source, excluding private/generated files. The provenance file records the base commit and explicitly states that local working changes may be included. No signing identity or credentials are required, and no VM is started by the build.

The isolated `desktop/macos/runtime` support originates in the supplied macOS distribution. During packaging it is overlaid into the bundled source snapshot. Its container-scoped entrypoint allows only the managed container interface behind the host-loopback publish; canonical `harness/ui/server.py` and `harness/cli.py` are not rewritten. Existing Linux execution, peer checks and owner controls remain active.

## Verification limits

The build can verify native compilation, universal architecture, bundle metadata/icon, source inclusion and host/runtime parser tests without provisioning Linux. A successful build does not prove first-time VM provisioning, real owner email, provider sign-in or an agent run. Those require a real first start with the listed prerequisites. The app presents missing prerequisites honestly and preserves VM data after failed startup.

## Mac app controls

Use **⌘N** for New Conversation and **⌘,** for Settings once the workspace is open. **View → Home** returns to the existing home view. These controls follow the existing sign-in and modal guards; they do not start agents or the runtime. Edit provides standard Undo, Redo, Cut, Copy, Paste and Select All. Runtime lifecycle actions have no keyboard accelerators, so **⌘R** no longer starts or reconnects a backend.

Closing the main window keeps Haskap and any running work available. Click its Dock icon to reopen the same window; its size and position are remembered. **⌘Q** quits, using the existing prompt to stop the VM or leave it running. Closing a window is not a request to stop an agent run.
