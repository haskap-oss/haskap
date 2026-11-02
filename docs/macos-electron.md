# Haskap for Mac: Electron and the Linux interface

The Mac Electron build serves the **same `harness/ui/index.html`, page modules,
fonts and assets as Linux**. It does not recreate the interface in SwiftUI.
Theme presets, seasonal logos, custom colors, fonts, background effects,
hold-to-arrange gestures, hide/restore controls and layout persistence all use
the existing frontend implementation. The renderer has no Node access or
privileged preload; Chromium sandboxing and same-origin restrictions stay on.

## What works, and what is still being ported

The application window and local authenticated API run on macOS, with **no VM,
Lima, Docker or container startup**. Owner enrollment/sign-in and API access
retain their existing session, email verification and same-origin checks.
Opening the application does not start the backend; click **Start Haskap**.

**Native agent execution is unfinished.** The current engine uses Linux
namespaces, Landlock and seccomp for agent, terminal, editor, Git and browser
isolation. Those checks remain enforced. This Mac build cannot yet run the
complete planner/build/review pipeline without a macOS isolation port. An
Electron package or successful model connection test does not prove that port
is complete. It never silently falls back to a VM or unconfined agent commands.

The existing stopped Haskap VM and its data are separate and untouched. The
older AppKit/WebKit application remains a legacy build; the new Electron app
does not use its VM launcher. Windows/Linux packaging keeps its existing
platform backend and also uses the canonical frontend.

## Native workflow port status

The source includes an experimental native workflow backend. It remains off
in the application launcher while complete app-level build/review/Git approval
validation is unfinished. It does not replace the installed chat path yet.

Individual native tests now cover the outer filesystem boundary, scoped record
promotion, real SDK editor and terminal execution, protected inputs and
cancellation. A live canonical Claude Task Planner turn read a disposable
repository successfully. Three complete existing engine fixtures also passed
with simulated agents and real native Git/check execution; their model answers
were scripted, so they do not establish live independent model review.

macOS refuses a second Seatbelt policy inside an existing sandbox. The native
implementation therefore keeps a scoped execution broker in the trusted outer
supervisor. It applies each tool's policy in a separate child and requires a
one-use pipe proof of actual read/write/signal denials before accepting that
child as ready. Tools receive neither the broker authorization file nor its
key. The trusted worker's local model and registry proxies receive exact
per-run loopback ports. Browser isolation and open command networking are still
refused. Native ChatGPT workflow execution still needs its own runtime port.

The backend uses the deprecated macOS `sandbox-exec` interface and tests its
behavior rather than assuming availability. Darwin process cancellation uses
kernel start times and kqueue exit observation; it does not claim Linux's
atomic pidfd signal guarantee. The stopped VM and the installed application
remain unchanged during these disposable-fixture tests.

## Build and install

On macOS, with Node 22.18+ and Python 3.12+ installed:

```bash
npm ci --prefix desktop/electron
CSC_IDENTITY_AUTO_DISCOVERY=false npm run dist:macos --prefix desktop/electron
```

The output is under `desktop/electron/dist`. Use the architecture matching
your Mac. To build only the unpacked app, use `npm run pack` instead.
Development builds are not Developer ID signed or notarized. A packaged
download exists only when a real artifact link is provided.

Install the pinned local Python runtime explicitly, using
[uv](https://docs.astral.sh/uv/):

```bash
python3 desktop/native-macos/runtime/bootstrap.py --install
```

This creates `~/Library/Application Support/Haskap Native/runtime` and installs
the hashed dependencies plus the local vendored SDK. It installs no VM or
system daemon and starts no model requests. Keep the source installation in
place while its editable runtime packages are used. Re-run the bootstrap when
moving/updating that source. A future release should bundle a relocatable
Python runtime instead; this development package does not pretend to do so.

Drag `Haskap.app` to Applications. Start it, click **Start Haskap**, and complete
the normal owner setup form. Set the new owner password and Gmail app password
yourself; do not enter them into a chat transcript. The app uses a distinct
local store at `~/Library/Application Support/Haskap/backend-data`, not the VM
volume. The API binds only `127.0.0.1:8765`. A conflicting listener is refused,
never silently reused. Its setup grant is delivered privately to the workspace
and is excluded from startup logs.

**Backend → Stop backend** and quitting the app stop only the local process
this Electron instance started. Neither action starts/stops/deletes the retained
VM. Nothing starts at login.

## Accounts and testing

On Mac, **Settings → Models & usage → Model providers** detects the Claude and ChatGPT accounts
already signed in on this computer. It does not show the Linux `setup.sh install`
instructions. For a connected Claude account, choose **Start conversation** and
send a message in the main home-page composer. The main box uses the connected
Claude account directly, without a separate chat button or a Task Planner model
setup requirement. All original API and subscription connector cards remain
below the Mac account section. This native conversation has an explicit empty tool
list, no repository access, commands, MCP servers or customizations. It is
separate from the Task Planner/build/review workflow, whose isolation port is
still unfinished. No Linux workflow provider records or credentials are forged
to enable this.

**ChatGPT conversation.** A ChatGPT account signed in to the official Codex CLI
(`codex login`) can also answer on the main page, with the same boundary. Haskap
runs `codex exec` from an empty private folder with the user's Codex
configuration and rules ignored, the MCP server table emptied, every tool
feature off (shell, patching, browser/computer use, apps, plugins, skills,
sub-agents, web search), approval `never`, a read-only sandbox, nothing
persisted, and a model list rewritten so no model carries a patch, code-mode or
search tool. `tests/native_runtime/test_chat_codex.py` runs the real CLI against
a local fixture Responses server and checks that the request offers the model
**no tools** and none of a user-configured MCP server. A reply that arrives with
any command, file, MCP, search or warning event is discarded. Chat is offered
only with the verified Codex CLI version (`native_codex.CHAT_VERSION`, 0.160.1)
and is refused while managed Codex settings (`/etc/codex`, a managed
`com.openai.codex` preference) exist, since those are not covered by
`--ignore-user-config`.

### Mac wording instead of Linux commands

The canonical frontend is byte-identical to Linux. In the Mac app the API adds
`native_macos.platform = "macos"` and a wording table (from
`harness/ui/platform_text.py`) to `/api/meta`, `/api/auth/status` and
`/api/setup/status`; the page uses it to replace Linux-only instructions, and
the API rewrites the same text in setup, sign-in, provider, installation and
capability answers (never conversation or run records). In practice:

- A new setup link: **Backend → Stop backend**, then **Backend → Start / reconnect**
  (the launcher issues a fresh grant while no owner exists).
- Owner recovery (`./setup.sh recover-owner` on Linux) is said to be not yet
  available in the Mac app; the Electron **Backend → Owner recovery** item has no
  native implementation yet.
- Install hints name the official macOS CLI (`claude auth login`, `codex login`)
  instead of `./setup.sh install …`; components the Mac app cannot install (CAD
  tools, document readers) say so.
- Restriction texts name Seatbelt rather than Landlock/bubblewrap; browser roles,
  Kimi Code and the app-scoped probe mode are said to be unavailable on the Mac.

Linux and Windows send no `native_macos`, so they keep their existing text.

### Connectors in the Mac app

| Connector | Mac app status |
| --- | --- |
| Claude subscription (Mac accounts) | Works: the official CLI's own sign-in, text conversation only. |
| Claude subscription (workflow card) | Unavailable until native workflows are enabled; the Linux terminal sign-in command is not shown. |
| ChatGPT (Mac accounts) | Works with Codex CLI 0.160.1 and no managed Codex settings; text conversation only. |
| ChatGPT (Continue with ChatGPT card) | Sign-in works natively (OpenAI returns to a 127.0.0.1 listener on this Mac); workflow use waits for native workflows. In Electron the sign-in page opens through the link the card shows, after the app's external-link confirmation. |
| Kimi Code | Unavailable: its CLI runs only inside bubblewrap and has no macOS sandbox. |
| GLM Coding Plan | Key can be saved; unavailable to run (its Z.ai-only network sandbox is Linux-only). |
| Anthropic, OpenAI, OpenRouter, Kimi Platform API keys | Keys are checked and stored natively; agent use waits for native workflows. |
| GitHub | Token paste works natively (no callback). |

Native code emails direct the person to enter the code in the Haskap app on the
Mac where it was requested; browser emails still name their actual origin.
Authentication origin/binding checks remain unchanged. When a local checkout is
selected, the sidebar says **Connected to folder-name**, including when a GitHub
account is also connected;
the tooltip still explains that publishing needs GitHub authorization.

Claude Code and Codex maintain their own official local sign-ins. A successful
CLI login or fixed-prompt model probe verifies that CLI account only; it does
not enroll Haskap's owner or migrate the isolated backend's provider records.
The Linux provider/broker execution integration still needs its macOS port.
Credentials are never copied into Electron preferences or renderer IPC.

Run desktop policy/process tests:

```bash
npm test --prefix desktop/electron
python3 -m unittest discover -s tests/native_runtime -q
```

To exercise the real API in a temporary data folder, set
`HASKAP_NATIVE_RUNTIME_PYTHON` to the installed runtime's Python before running
the second command. This verifies health, owner/session protection,
cross-origin refusal, first-run setup grant and owned-process cleanup; it makes
no model call and does not claim a working native agent sandbox.


## Experimental workflow port status (October 29)

The app still uses its existing Claude conversation path. Native workflow
execution remains disabled. The source includes a per-tool Seatbelt broker,
protected input handling, native process supervision, fixed Claude MCP tools and
an experimental publisher-pinned Codex adapter. The broker avoids unsupported
nested Seatbelt policies by starting each tool from a trusted host service.

Actual native tool and simulated-model engine fixtures pass. A real Claude Task
Planner also read a disposable repository through the canonical tool path.
These checks do not prove an app-level build with independent live review.
A same-user tool can read another process's arguments with KERN_PROCARGS2;
the same-user readiness control still detects and reports this.

The [native worker identity helper](../desktop/native-macos/worker-helper/DESIGN.md)
is now implemented: a pool of hidden non-login worker UIDs, a fixed non-root
slot launcher started on demand by launchd `UserName`, connection-bound slot
leases that are reused only after every slot process has ended, and the same
per-tool Seatbelt policy inside the slot. Installing it needs administrator
rights and is done by the person, from the repository root:

```bash
desktop/native-macos/worker-helper/install.sh --dry-run   # review the plan
sudo desktop/native-macos/worker-helper/install.sh        # install / update
sudo desktop/native-macos/worker-helper/uninstall.sh      # remove (journaled)
```

With `HASKAP_NATIVE_WORKFLOWS=1`, readiness now also requires that helper to
be installed and valid, and its kernel controls to pass from inside a worker
UID: KERN_PROCARGS2 cannot read an owner fixture's or another slot's
arguments, plus every existing file, protected-input, signal, process-group
and network control. Without the helper, readiness is refused and the app
says the helper is not installed. Even with it, readiness stays refused until
workflow candidates are staged into worker run roots (engine work, not done
yet). No helper has been installed on the development Mac, so its real-UID
controls have not run yet; tests that need it skip.

Native Codex's managed-preference startup problem is fixed with an exact
read-only identity-service lookup and Codex preference-domain grant. A real
offline session now verifies effective configuration, the sole Haskap MCP
connection and positive/negative filesystem controls. No account or model was
called. Effective configuration checks still run before any thread/model call.

Launcher readiness, Electron handshake and API metadata share one capability
decision. Only an explicit, verified workflow state bypasses the separate
tools-disabled home conversation path. The default app remains in chat mode
until the worker identity boundary is installed, verified and wired to staged
workflow workspaces.

OpenRouter is available in the shared Model providers settings. Its connector
and automatic role recommendations apply to all desktop backends; the Mac
execution limitation still applies. See [OpenRouter setup](providers.md#openrouter).
