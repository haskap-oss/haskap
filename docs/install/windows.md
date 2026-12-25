# Windows (experimental)

Native Windows support is **experimental**. Haskap runs on Windows itself, with no Docker,
WSL or virtual machine (only the entries that have no Windows build or run Linux containers use
[this PC's Linux VM](#what-runs-in-linux-this-pcs-linux-vm)), and has been run on a Windows 11 PC (x64): the sandbox passes every
check, the app starts and serves its interface, catalog entries with a Windows build install
and run confined, and Haskap's own checks and git run confined. Windows 10 and Windows on Arm
have not been run yet. The desktop app runs Haskap this way too, by default ([below](#the-desktop-app)).

## Installing from a checkout

You need Windows 10 (1809 or later) or 11, git to clone the checkout, and the Python install
manager (from python.org, or "Python Install Manager" in the Microsoft Store). No administrator
rights.

```powershell
git clone https://github.com/haskap-oss/haskap
cd haskap
.\setup.ps1
```

`setup.ps1` is `setup.sh`'s Windows form, with the same commands: it installs Python 3.12 for
you when it is missing, makes Haskap's own Python environment from `requirements.lock` (each
package checked against its hash), checks this PC, installs what is missing, starts Haskap in
the background and opens its setup page. `.\setup.ps1 status`, `.\setup.ps1 stop`,
`.\setup.ps1 check`, `.\setup.ps1 install entry:<id>` and `--required-only` work as they do on
Linux. If PowerShell refuses to run scripts, run it once as
`powershell -ExecutionPolicy Bypass -File .\setup.ps1`.

Haskap runs git only at 2.45.1 or later. A Git for Windows that recent on `PATH` is used as it
is. Where there is none, or it is older, setup installs Haskap's own git: Git for Windows'
MinGit, pinned by sha256 in `config/toolchains.yaml` (`mingit`), downloaded from its release
into Haskap's toolchains folder and run unmodified, also with `--required-only`. A Git for
Windows on `PATH` still comes first once it is recent enough: it has the bash that some entries'
build scripts run in, which MinGit has not.

## What it does

Each catalog entry runs in its own AppContainer with no network and no capabilities. It can
reach only the folders it is given, and every process it starts belongs to a job object that
ends them all when the run finishes. The entry reaches its model and the web only through
Haskap's proxy, as on Linux and macOS. Haskap's own confined work (git in a copy an agent
wrote, the target's checks, the archive reader) runs the same way, in a jail of its own.

Before anything runs confined, Haskap checks that the confinement really works: secrets stay
hidden, read-only folders stay read-only (also inside a writable one), no internet, and the
whole process tree ends. If any check fails, it refuses to run entries natively.
`harness sandbox-check` (`.\.venv\Scripts\python.exe -m harness.cli sandbox-check`) shows each
check.

Haskap's own folder lets in only you (and Windows' SYSTEM and Administrators), wherever it is.
The first time a jail runs, Haskap's Python folder and its Python environment are made readable
by every AppContainer, as Program Files is (they hold only public code), so later launches start
in about a second.

Almost every catalog entry names Windows and installs there; the few without a Windows build run
in [this PC's Linux VM](#what-runs-in-linux-this-pcs-linux-vm). Those that name it run each one's own
Windows build, or the same source on Windows' builds of the programs it runs. Every download is checked
against its pinned digest. Tar
archives are unpacked by Haskap itself, because the last Python 3.12 installer for Windows
(3.12.10) has the known `tarfile` filter bypasses; nothing in one becomes a link.

Some pinned sources have paths longer than Windows' old 260-character limit (opengrep's tests
do). Haskap tells git to accept them; Python needs Windows' long paths setting on (off by default;
the Python installer offers to turn it on). If an install says a path is too long, an
administrator can turn it on once:
`Set-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem LongPathsEnabled 1`.

Git in Haskap's sandbox (an agent's change, a crew's copy) looks at every folder above the
repository before it writes, and the GitHub Copilot CLI's module loader, like Node's for some
entries, looks at every folder above its files, the drive's root too. Windows lets no sandboxed
program look at `C:\` or `C:\Users`, and only an administrator may change that. Haskap
does not ask for it: each of these programs is shown those folders as holding only the way down
to its own places (empty folders, read-only), so it runs on a PC as Windows sets it up.

Codex on the ChatGPT plan, Claude Code on the Claude plan, GitHub Copilot, and the GLM and Kimi
Code plans run in the sandbox too. Each reaches only its own provider's hosts, through a gate Haskap runs
outside the sandbox. Kimi Code's server is reached through a relay inside its sandbox, because
Windows lets nothing outside an AppContainer connect to a program inside one.

Three things work differently for a program in Windows' sandbox, and Haskap allows for each:

- Node: a program in an AppContainer may make a named pipe only under its own
  `\\.\pipe\LOCAL\`, and Node's own pipes for a child's input and output are named
  elsewhere, so Node would stop for good at the first program it starts with pipes (a hook, an
  MCP server). Haskap's sandbox gives every Node program a small preload, in `NODE_OPTIONS`
  after any options of its own, that makes those pipes where Windows allows them. The same
  preload gives `fork`'s message channel (and `spawn` with an `ipc` entry in its stdio, in
  Node's JSON serialization): the child connects to a pipe under `\\.\pipe\LOCAL\` by name, and
  its own copy of the preload gives it `process.send` and `'message'`. Passing a socket or
  server over that channel, and Node's "advanced" serialization, are not supported there.
- Python 3.12.4 and later make a private folder (`tempfile.mkdtemp`, pytest's cache and
  `tmp_path`) with an access list of its own, which a program in an AppContainer may not set, and
  Python then tries again without end. Haskap's sandbox puts a `sitecustomize` first on
  `PYTHONPATH` that makes such folders with the access list they inherit, which in the sandbox
  is already private to you and the sandbox. A project's own `sitecustomize` still runs after
  it. The same `sitecustomize` names Python's `multiprocessing` pipes (its `Queue` and `Pipe`)
  under `\\.\pipe\LOCAL\`, as Node's preload does for Node, so a program that hands work to
  a worker process (AIDE runs each script its model writes so) works in the sandbox. A Python
  program started with `-I` or `-E` does not get it.
- `cmd.exe` in the sandbox cannot start a program named by its full path (it says "Access is
  denied"), but starts one it finds on `PATH`. Haskap's hooks are written that way. A test
  command that is only a program named by its full path and its arguments is started directly,
  without `cmd.exe`; one that uses `cmd.exe` itself (`&&`, `>`, `set`, `%VAR%`) must name its
  programs as `PATH` finds them (`python -m pytest`, not `C:\...\python.exe -m pytest`).

ShellCheck's "fix" applies its changes with git: install Git for Windows in Program Files,
where every sandboxed program may run it.

A skill pack's MCP server may name a different program per platform (REA's MCP server runs
its pinned `node.exe` on Windows). A pack's brief names every folder with forward slashes on
Windows too, so its commands work in BusyBox's shell, PowerShell and JavaScript alike, and
writes `{exe}` for the `.exe` Windows needs. Slidev and Motion Canvas lock their native
packages for every platform as optional packages, and npm installs the one for the PC it runs
on. A big npm install on a slow connection may take up to an hour before Haskap gives up on it.

Commands an agent runs in Haskap's workspace run in BusyBox's POSIX shell (busybox-w32, pinned
by sha256 in `config/toolchains.yaml`), confined like the rest, with no network: Git for
Windows' sh ends at once inside an AppContainer, and Haskap's command check reads POSIX shell.
Setup installs it; `.\setup.ps1 install busybox` installs it on its own. Its folder also holds a
`python3` that runs Haskap's Python, which has no `python3.exe` on Windows. Without it, workspace
commands are refused, saying why, and reading, writing, searching and extracting files in the
workspace still work.

Windows starts a program by name only if it is an `.exe`, and cannot run a `#!` script at all.
Where Haskap needs such a program (a host agent's wrapper inside an orchestrator, a skill pack's
tool, Haskap's checked shell and checked server, Codex Security's `CODEX_CLI_PATH`), it writes a
small `.exe` from distlib's launcher (`t64.exe` from distlib 0.4.5, pinned by sha256 in
`config/toolchains.yaml` and installed with BusyBox) with the command it runs inside: a tool
script runs on the interpreter its `#!` line names (the pack's own Python, Haskap's, BusyBox's
sh or the pinned Node), and Haskap's shells run their checked lines in BusyBox's sh. A tool
whose interpreter has no Windows form (Ruby, Perl) is refused, saying so.

Windows has no exec: BusyBox's sh imitates it by starting the program and waiting for it. When
that sh is the first program of a jail and its last command is another program (`sh -c "a; b"`
where `b` is not a shell built-in), what `b` writes is lost inside an AppContainer, whatever `b`
is. Ending such a line in `; exit $?` keeps `b` an ordinary child, and its output arrives.

A program that holds a run's grant keeps it from the commands it starts: they are started
without it, and on Windows no other process of its AppContainer may read it, write to it or copy
from it (any process of the same AppContainer could otherwise read its memory). Haskap's launcher
gives each process that holds the grant an access list of its own as it starts, before its first
instruction (`harness/platform/windows/windows_private.py`): the jail's other programs may only ask whether
it runs, wait for it and end it. A Python program that holds the grant closes itself. A process of
one run cannot open another run's at all: each run is an AppContainer of its own.

gstack installs on Windows x64 from Bun's Windows build of its pinned Bun and the Windows files
of the Chrome, FFmpeg, gh and glab it pins, each by its sha256. Its build is gstack's own bash
script, which Haskap runs, as gstack's setup does on Windows, in Git for Windows' bash (it needs
that Git's `bash` and `perl`). Its browser's server runs on the pinned Node there, as gstack
does on Windows (Bun cannot drive Playwright's Chrome on Windows). Because Windows runs no `#!`
script by its name, Haskap's Chrome wrapper is compiled into `bin\chrome.exe` by the pinned Bun,
and `gbrain` is a short script that BusyBox's shell runs. Every browser gstack starts on Windows
is Chrome Headless Shell (the same Chrome for Testing build): full Chrome cannot start inside the
jail, because its crash reporter needs a named pipe that an AppContainer may not create. So a
headed browser runs without a window and without gstack's sidebar extension, and its live view on
port 7690 is the run's preview, as on Linux.

A skill pack that runs another agent itself (gstack's `codex` and `gemini` reviews, Anthropic
Skills' skill-creator, Matt Pocock's handoff) gets that agent's pinned `claude`, `codex` or
`gemini` on Windows too, as a small `.exe` Haskap writes beside the pack. It runs in the same
sandbox under the same controls as on Linux: its shell tool is PowerShell, every command it runs
goes through Haskap's check, and nothing it starts is given its key. Codex cannot start a local
tool server inside the sandbox on Windows, so Haskap serves the web tools it gives Codex over a
local port only that run can reach.

Entries that check every command before it runs (on Linux, seccomp stops each exec and asks
Haskap) are checked on Windows too: the jail's launcher starts the entry as the debugger of its
whole process tree, a right Windows gives you over the programs you start, with no
administrator. Each new process waits before its first instruction while Haskap reads its
program and command line and asks the same safety check as on Linux. A refused program is ended
before it runs; its exit code is 126, and a line on its standard error says why. A process that
switches off the debugger's hold on its own children ends the whole jail. Every start is written
to the run's exec record.

An entry's jail has no network of its own (its AppContainer is given no internet capability):
its one way out is a forwarder inside the jail to Haskap's gate, which its proxy variables
(`HTTPS_PROXY`, and `HTTP_PROXY` for an entry that reads the public web) name, with
`NODE_USE_ENV_PROXY=1` for Node. Its own hosts, the public web pages it reads (ports 80 and 443
only, checked and recorded by the same gate as on Linux) and the model hosts its tools hard-code
all go through it: for those, the forwarder stands in for the host with a certificate from the
run's own authority, trusted only inside the jail, and sends the request to Haskap's proxy on
the run's grant. A program that ignores its proxy variables reaches nothing at all.

WHOIS look-ups (GuardDog's) and the person's own service hosts that an entry's accounts name
(a GitHub Enterprise Server, an S3-compatible server) go through the same way out, by name.
There is no transparent way out, so nothing redirects their ports. A client that honours
`HTTPS_PROXY` asks the gate for the host and port, and the gate allows a service host on its own
ports and a WHOIS server, by its name, on port 43. A Python program's own socket to one of those
ports (python-whois opens one itself) is carried the same way by the jail's `sitecustomize`
(`HASKAP_TUNNEL_PORTS`), an asyncio client's too.
Mail address checks (lychee's `--include-mail`) are carried the same way, with no
administrator. lychee looks up each domain's MX records with its own resolver, then reaches the
mail server on port 25 by name. Neither honours a proxy setting, and Windows has no way to
redirect them, so the jail's launcher, which already debugs every process of the jail, steps in
for lychee's own calls. It points them at small stubs in lychee's memory when it starts:

- The computer's DNS servers, as lychee reads them, are the jail's mail relay alone. The relay
  is a DNS server that the forwarder in the jail runs on an address of the container's own
  loopback (`127.53.x.y`). It answers an MX query with the mail servers the gate gives, as the
  Linux jail's resolver does. Windows keeps UDP port 53 for itself, even inside a container, so
  the relay listens for UDP queries on another port. lychee's queries to port 53 are sent there,
  and the answers are handed back to lychee as coming from port 53, the address it asked.
- A mail server's name is looked up by the gate, which answers with its public address.
- A connection to port 25 goes to the relay instead, from a loopback address that stands for the
  address it asked for. The relay asks the gate to connect to that address's port 25.

The gate allows a connection only to a mail server's address that an MX look-up gave, or to a
domain literal's public address (`user@[203.0.113.7]`), and records each look-up and connection
as on Linux. The jail is given no network: every connection still leaves only through its way
out.

An entry whose program takes no proxy setting can have its web calls carried the same way, as
SteamCMD's entry does. SteamCMD takes no proxy setting, so its entry asks for its calls to be
carried (`sandbox.windows_web_calls`, allowed only with the
public web). In every module of each of its processes, steamclient64.dll among them, which it
loads after it starts, the launcher points its name look-ups (`getaddrinfo`, `gethostbyname`) at
the gate, which answers with a public address, and its connections to ports 80 and 443 (by
`connect`, and by `ConnectEx`, which a program asks `WSAIoctl` for, as SteamCMD does) at the
relay, which asks the gate to connect to that address and port by the name it was looked up by.
The gate allows them by its rules for the public web and records each. Only 64-bit programs are
carried. Valve's bootstrapper is 32-bit, so it is updated to SteamCMD's 64-bit build by the
sign-in, which has Windows' own internet access. Until you sign in, its launcher says so.

An AppContainer shares the PC's TCP ports. A server the person runs on this PC (a Qdrant
server, a model server on `localhost`, a target app) already holds its own port, so the forwarder
in the jail listens on a free port instead. Every `localhost:PORT` and `127.0.0.1:PORT` in the
program's arguments and environment is rewritten to that port, and the forwarder carries each
connection to the real server through the way out. A port named only in a file the program reads
is not rewritten.

An entry's installation, a pinned toolchain's folder and a pinned upstream source hold only
public code. The first jail that reads one makes it readable by every AppContainer, as Program
Files is, once. Later launches then add and remove no access-list entries on their thousands of
files. All Haskap processes on the PC take one lock to change an access list, so this keeps
launches from waiting on each other.

An installation or a pinned toolchain is built in a temporary folder that Python makes private
to you (its access list inherits nothing), and Windows keeps a folder's access list when it is
moved. So once one is in place, Haskap gives it, and every file in the shared data store, the
access list of the folder it is now in. An entry's data files (model weights) are copies of the store's
on Windows, not hard links. A hard link would share one access list across every installation
that holds the file, so one jail's grant and revoke would reach another's. The copies use more
disk space.

A confirmed target app on your PC's loopback (a server you run, which an entry with a target
scans or tests) is reached through the same way out's proxy, and the gate lets it reach only that
address. On Windows a jail's loopback ports are your PC's, so no listener in the jail can take the
target's own port (as one does on Linux). A port an entry exposes to your PC for a run (OWASP
ZAP's proxy for your browser) is always at a port Windows picks, never the jail program's own.

Webhooks an entry runs for your own services to call into (Hermes Agent's BlueBubbles, LINE,
Teams, WhatsApp Cloud, SMS and A2A servers) are carried in on Windows as on Linux. Haskap listens
at the port and address your connected account names, and carries each call through the same
in-jail bridge as a live preview. Because the jail's ports are your PC's, its server listens at a
port Windows picks, on the jail's loopback, given by the account's port and host variables (Hermes
reads them from its environment there, not from its `.env`).

OWASP ZAP runs without containers on Windows x64, in its own jail: ZAP's own 2.17.0
cross-platform release on Eclipse Temurin's Java 21 JRE, both pinned by sha256, started as
`java.exe -jar zap-2.17.0.jar`, never its `zap.bat`. Its baseline, full and API scans run ZAP's
Automation Framework on a plan Haskap writes, with the same steps and the same JSON, HTML, Markdown
and XML reports as its scan scripts. Those take only `-m`, `-T`, `-z`, `-I` and `-s` of the
scripts' options there; the others drive its Linux container's scripts and are refused. Its
automation, daemon and proxy entry points run as on Linux. Its upstream proxy is the jail's way
out. Its GUI is not there: on Linux it is Webswing from ZAP's Docker image.

MLT runs without containers on Windows x64 too: its `melt`, `ffmpeg` and `ffprobe` are MLT's
own Windows build of the same release (melt 7.42.0), from Shotcut 26.10.5's official win64 zip
(Shotcut is MLT's own editor), pinned by sha256 and run in the host agent's own sandbox, with
no network. Its manifest says so per platform (`install.platform_method` and
`sandbox.platform_needs`). melt takes about 20 seconds to start on Windows, as it loads its
plug-ins.

Impeccable runs on Windows x64 with its engine's own Windows build
(`impeccable-windows-x64.exe`, the digest its skill's `engine-checksums.txt` records) and the
win64 build of the pinned Chrome Headless Shell; its host runs the skill's own Windows launcher,
`scripts\impeccable.cmd`, which its `IMPECCABLE_BIN` points at the installed engine.

A Python package that an entry needs and whose project publishes only its source (Docling's
webrtcvad, GPT Researcher's sgmllib3k) is built as the entry installs, in a jail of its own
with no network, as on Linux: the pinned Zig (`config/toolchains.yaml`, Zig's own Windows build)
is its C and C++ compiler, named to setuptools as its MinGW compiler, so neither Visual Studio
nor any other compiler on your PC is used. The first build of an installation takes a few
minutes more while Zig prepares its C library. An entry's Python environment is compiled as it
installs (its `.pyc` files), because in the sandbox its folder is read-only and Python would
otherwise compile every module again at each start.

A program that an entry needs and whose project ships it for Windows only as an installer (the
Tesseract OCR engine OCRmyPDF and Docling use, and Ghostscript for OCRmyPDF) is never run as an
installer. Haskap downloads it, checks it against its pinned sha256 and takes its files out with
the pinned 7-Zip (`config/toolchains.yaml` `seven_zip`), which reads installers made with NSIS.
7-Zip runs in a jail of its own that has no network, reads only the installer and writes only an
empty folder. Haskap then copies the files it needs into the entry's installation, leaving out
the installer's own plug-ins and uninstaller. 7-Zip itself is taken out of 7-Zip's installer the
same way, by its standalone `7zr.exe`. The first such install takes a few minutes more. OCRmyPDF's
`--clean` and `--clean-final` use unpaper, and its higher `--optimize` levels jbig2enc and
pngquant, whose projects publish no Windows build: Haskap pins MSYS2's Windows builds of them and
the libraries they load, from MSYS2's signed package database, and unpacks only their programs,
DLLs and licence files, side by side in one folder of the installation that the sandbox may only
read, where OCRmyPDF finds the three programs on its PATH. unpaper reads and writes its pages with
FFmpeg's libraries, so its part is FFmpeg 9.1's and every DLL they load (its codecs, its network
protocols' TLS and SSH, librsvg's Cairo, Pango and GLib), worked out from each DLL's import table:
a 181 MB download that takes about 143 MB once unpacked, on top of OCRmyPDF's other files.

An entry that needs a display (on Linux an Xvfb of its own: Blender, Godot, text-to-cad's
snapshots) is given a desktop of its own on Windows: a new desktop in your sign-in's window
station that only you, the system and that run's AppContainer may use, made when the run starts
and closed when it ends. Its windows are never on your screen, it cannot read or send input to
your windows, and it has your graphics card's OpenGL as any program does. No administrator is
needed.

Windows' own `taskkill` cannot work in an AppContainer: it finds processes through WMI, which no
container may sign in to, and then waits for a password nobody can type. Most programs end what
they started with it (`taskkill /pid N /T /F`), so they would never finish. Haskap's launcher, which
sees each program start, does what `taskkill` is asked in its place, with its words and its exit
code, for the processes of that jail only (`harness/platform/windows/windows_taskkill.py`).

A pack's own sign-in with its vendor (the Sign in button of Impeccable) runs in an AppContainer too,
on a console of its own whose questions the page shows
(`harness/platform/windows/windows_terminal.py`). It is the one jail given the internet directly, as it is on
Linux: it may open connections to the internet, and none to this PC or your local network. It has
only the pack's installation, to read, and that account's folder. An entry's run never has it, and a
jail that asks for both it and Haskap's way out is refused.

Codex Security keeps its sign-in and history in folders that must be yours alone, and on Windows it
checks every identity that may open them, or change the folders above them. Inside the sandbox
it cannot ask that itself: a sandboxed program may not read the access list of `C:\` or `C:\Users`,
may change no access list, and is an identity of its own on every folder it is given. So in the
sandbox **Haskap answers this one security check of Codex Security's in its place**, with two small
programs in `adapters/codex_security_adapter/shim` (`haskap_private_folders.cjs`, loaded in its
Node, and `haskap_private_folder.py`): they give the
access lists as they are, those of the folders above as Haskap read them just before the run, and
leave out one entry, the sandbox's own, which is Codex Security itself. Codex Security still
judges everyone else, and refuses to run when another account of this PC may change those folders;
what those programs cannot read is refused too. Its own files are not changed.

A program in an AppContainer may make a named pipe only under `\\.\pipe\LOCAL\`, and many programs
name theirs elsewhere: a terminal's pseudo-console (ttyd, which VHS, mini-swe-agent's inspector
and mutmut's browse view run), the pipes a runtime makes for what it starts. An entry that runs
such a program says so in its manifest (`sandbox.windows_pipes`). Haskap then gives each process
of the launch a device map of its own, a feature of Windows, in which `\\.\pipe\` is the
container's own pipes, so a pipe of any name is made and opened there. It is set from outside as
each process starts, before it runs, and the programs themselves are run as they are pinned. No
pipe outside the container can be reached by it. Two other ways of making pipes are put
right as each process starts (`harness/platform/windows/windows_ntdll_calls.py`). A pipe made for "its
owner only" shuts out an AppContainer, even the program that made it, so the container is named
in its access list too; GitHub Copilot CLI makes the pipes of every program it starts this way.
And Rust's library makes the pipes of what it starts in the folder of all pipes, which is opened
for it by its device.

A program in the jail may look at each folder above the places it is given (the drive's root,
`C:\Users`, your own folder) but not list what is in them. esbuild, which Vite runs at every
build, lists every folder above the project as it looks for `node_modules` and `package.json`,
and stops at the first it is refused. An entry that runs it says so in its manifest
(`sandbox.windows_lists_above`: Motion Canvas, Hyperframes, Slidev, Claude Code Game Studios),
as does CodeQL, whose Java finds each path's real name by listing every folder above it.
Each of those folders is then listed as an empty folder of the jail's own, which it may only
read, as on Linux the folders above a jail's mounts hold nothing but the way down. It is put
right in the same way as the pipes, as each process starts. Only a folder the program may
already look at is listed so: any other folder, and every file, is refused as before.

MSYS2's runtime (`msys-2.0.dll`, Cygwin's), which the bash a pack pins for its hook scripts runs
on, makes the folders of its named objects as `\BaseNamedObjects\msys-2.0S5-<key>` and
`\Sessions\BNOLINKS\<session>\msys-2.0S5-<key>`, and the pipes of a command substitution or a
pipeline in the folder of all pipes, none of which an AppContainer may make: bash stops before
its first line. An entry that runs it says so (`sandbox.windows_msys`: Academic Research Skills,
and Paper2All for Paper2Video's merge script),
and each such name is then made the container's own as each process starts, in the same way
(`harness/platform/windows/windows_msys_names.py`): its folders in the container's own folder of named
objects, and its pipes under `\Device\NamedPipe\LOCAL\`, where Windows puts the container's
own. Nothing outside the jail sees them, and every other name is left as it was. As it starts,
the runtime also gives its token's default access list, and its own process's, to its user,
SYSTEM and the administrators alone, which would shut the container out of every pipe and
process it makes (`prefork: couldn't create pipe process tracker, Win32 error 5` at its first
fork); each is given this user, SYSTEM and the container instead, as the jail's pipes are. So is
each named object it shares between its processes (its shared memory, events, mutexes and
semaphores), which it makes for everyone but not the container (`fatal error in forked process -
CreateFileMapping shared.5, Win32 error 5`), and so is the link each process makes from its
Windows process id to its own (`winpid.<id>`), which a parent reads to learn its forked child's:
unread, the parent took the child's id for 0 and went on as the child too. In an AppContainer, Windows also loads each program
and DLL that asks for a fixed address at a new address in every process, even where that address
is free, while the runtime's fork copies a child's memory from its parent by address: each child
ended as it started (`fork: Resource temporarily unavailable`). So the pack's MSYS2 programs and
DLLs are marked as they are installed to take the address Windows chooses for them instead,
which is the same in every process (a download's `shared_base`, `harness/entries/pe_base.py`):
that one bit of each file's header, and its checksum, are all that changes.

An entry that can use a GPU (its manifest's `compute.gpu`) is given this PC's on Windows too.
A program reaches a GPU on Windows through the graphics kernel (the `D3DKMT` calls that
Direct3D 12, DirectML and NVIDIA's CUDA driver all make), and Windows lets every AppContainer
make them, read the display driver's files in the DriverStore and read its registry key. So
Haskap grants nothing for it: no capability, and no change to a device's access list (which
would need an administrator). A run that asks for the GPU has that written in its jail's plan
(`harness/platform/windows/windows_gpu.py`); a run that requires one where Windows lists no hardware
display adapter is refused with that reason, and one that may use one runs on the CPU. On an
Intel GPU, a jail with nothing granted made a Direct3D 12 device, ran a compute queue to a fence
and made a DirectML device (`tests/platform/windows/test_windows_gpu.py`). Where the PC has an
NVIDIA GPU and NVIDIA's display driver (`nvcuda.dll` in System32), the CUDA layers of
Paper2All, Docling and AIDE install on Windows too, on the first run given the GPU: the PyTorch
project's Windows CUDA builds, which carry CUDA's libraries inside. Paper2Video is offered
there: its environment has PyTorch's Windows CUDA 12.6 builds, its launcher tells each speech
tool where its model is (Windows' sandbox lets no program make the links Linux's launcher
makes), and its merge script runs on a pinned MSYS2 bash with gawk and coreutils' `seq`,
`mkdir` and `basename`, in the same way as the hook scripts above. Kokoro TTS's and Godogen's
CUDA layers (onnxruntime-gpu with NVIDIA's CUDA 13 and cuDNN 9 wheels) install there too: each
of those wheels is published for Windows, and their lockfiles already hold the Windows wheels'
hashes beside Linux's, so ONNX Runtime loads NVIDIA's DLLs from the layer as it loads their
`.so` files on Linux. Godogen's background removal (`rembg_matting.py`) only tries the GPU when
`nvidia-smi` names one, which NVIDIA's own may not do inside the sandbox (see below), so
Godogen's runs on Windows have Haskap's `nvidia-smi` first on their PATH: it asks NVIDIA's and
passes its answer on, and only when that cannot name the GPUs does it name them from CUDA's
driver. If CUDA cannot start in the sandbox either, it still names the GPU, so rembg tries it
and says plainly that it is running on the CPU instead. It never quietly falls back to the
CPU. Entries whose GPU environments stay on Linux are the ones that are not on Windows at all:
DiffDock (Scientific Skills; its ESMFold path compiles OpenFold's CUDA extension) and
godogen_assets' local generators.

Because the graphics kernel is open to every AppContainer, a run that does not ask for the GPU
could reach it too; Windows shuts it out only with its win32k lockdown, which would also stop
every entry that opens a window. On Linux such a run is given no GPU device node. NVIDIA's
`nvidia-smi.exe` and its management library are in System32 and the DriverStore, which the
sandbox may read, and that library (NVML: `nvml.dll`, a loader of the DriverStore's own)
reaches the driver through the graphics kernel's escape calls, as CUDA does. But it also names
the driver's control device (`\\.\NvAdminDevice`), whose access list may not admit an
AppContainer and which Haskap cannot widen without an administrator, so `nvidia-smi` may fail
in the sandbox even where CUDA works. PyTorch's CUDA and ONNX Runtime's do not need it. A GPU in TCC mode (some data-centre cards), which Windows does not list as a
display adapter, is not used. CUDA in the sandbox has not yet been run on an NVIDIA GPU: the PC
this was built on has an Intel GPU only.

The vendor programs that run under terms you accept have Windows builds pinned too, each
fetched only once you accept its vendor's licence: the Unity CLI's `unity-windows-x64.exe`, and
the Android SDK's Windows command-line tools, platform-tools, build-tools, NDK, CMake, the
Android CLI and a Temurin JDK 17 (Google publishes only a sha1 for its parts; each was checked
against Google's `repository2-3.xml` and pinned by its sha256). The SDK's Java programs are
`.bat` start scripts; a run starts each one's own Java command without `cmd.exe`
(`adapters/_shared/injail/java_bat.py`), and a project's own `gradlew.bat` the same way. A
vendor's folders a sign-in keeps (Unity's in AppData) are junctions in each run's home into
Haskap's folder for the account. The Unity Editor itself is the person's own install, as on
Linux.

An entry that needs a browser (on Linux a browser in a bubblewrap jail of its own behind Haskap's
browser relay: browser-use, OpenHands, Hermes Agent) is given the same relay on Windows. Its
browser is Chrome Headless Shell, Chrome for Testing's Windows build (pinned by its sha256 in
`config/toolchains.yaml` as `relay_browser`), started by Haskap's Windows launcher in an
AppContainer and job of its own, separate from the entry's:

- It has no network capability. Its only way out is its gate's forwarder in the same
  container, which lets it reach public addresses on ports 80 and 443 and nothing else.
- It may read only its own folder and the folders you gave the run for uploads, and write only
  its private folders, the run's downloads folder and a profile Haskap keeps for the entry.
- Its job is held to 3 GB of memory and 512 processes, and every Chrome process ends with it.
- Its control channel is a pair of pipes Haskap makes and hands to Chrome by handle
  (`--remote-debugging-io-pipes`), so no debugging port is open anywhere. The entry reaches the
  relay, which checks every navigation, login, payment, download and command as on Linux,
  through a Unix socket served on its own loopback by a forwarder in its own container, at a
  port Windows picks.

Chrome's own sandbox cannot run in an AppContainer: it makes restricted tokens and
AppContainers of its own for its renderers, which a program inside one may not do. So Chrome
runs with `--no-sandbox` (its network service's sandbox off too), as it does inside bubblewrap
on Linux. Its renderers are then not sandboxed apart from the browser process, but every Chrome
process, renderers included, is inside the browser's AppContainer, which is the sandbox: a page
that took over a renderer could reach no file, no network and no program of yours that the
browser process itself could not, and the entry's own jail sees none of it. The relay does not
use the full Chrome on Windows: its crash reporter makes a named pipe outside
`\\.\pipe\LOCAL\`, which an AppContainer may not do unless its launch is given pipe names of its
own, as the browser roles' Chrome is (below).

Haskap's own browser roles (Browser acceptance, Visual inspector, and a saved agent with "Use the
app in a browser") need Google Chrome itself, as on Linux and macOS, and the Windows sandbox. On
Windows Haskap uses a Google Chrome only when Windows accepts its Authenticode signature:

- It looks for Chrome installed for you (`%LOCALAPPDATA%\Google\Chrome\Application`), then for
  every user (Program Files). Every program and library in that folder must carry a signature
  Windows accepts, made with a certificate that names Google LLC (pinned in
  `config/toolchains.yaml`, as the Mac's Developer ID team is). Chrome's own `chrome.exe`,
  `chrome.dll` and `chrome_elf.dll` must be Google's; a library Chrome carries from another
  publisher (Microsoft's `d3dcompiler_47.dll`) only one of the publishers pinned beside it.
  Haskap checks this itself, through Windows' `WinVerifyTrust`, not by asking PowerShell. A
  Chrome that fails, or any folder or file in it that is a link or a junction, is not used.
- When there is none, `.\setup.ps1 install chrome` (and setup's own run) installs Google Chrome
  stable of one pinned version into Haskap's toolchains folder, with no administrator: Google's
  own offline installer of that version, by the URL, size and sha256 Google's update server gives
  for it (`config/toolchains.yaml`, `browser`, x64 and ARM64). The installer is never run, so no
  Google updater is installed and this Chrome never updates itself (a newer one comes as a new
  pin): only the Chrome archive inside it is kept as it downloads, unpacked by the pinned 7-Zip in
  Windows' sandbox, and everything it holds must pass the same signature check before it is
  used. A Chrome you installed yourself is used before it, as it is, when it passes. On Windows
  on Arm the ARM64 installer is pinned too, but 7-Zip is pinned for x64 only, so there setup
  refuses to install it and only a Chrome you installed yourself is used.
- The Machines page counts "chrome" only for such a Chrome, and "bubblewrap" (the sandbox the
  roles need) once the Windows sandbox's checks pass. "python3" is Haskap's own Python, never the
  Microsoft Store's stand-in that a bare `python3` finds on Windows.

A tool that runs this Chrome is given its Application folder to read and run, and nothing more of
it; its launch's named pipes are its container's own, so Chrome's crash reporter starts in the
AppContainer. Chrome runs there with `--no-sandbox`, the AppContainer being its sandbox, as the
relay's browser does.

An entry's model cache is shown to its run at the cache folder's own place. Windows' Hugging
Face client keeps copies, not links, in it. For an entry that keeps its other downloads too,
each pinned repository's place among them is a junction to its checked files during the run,
since the jail cannot show one folder over a place in another. Haskap never follows a junction
it finds in a cache: it removes it as a link, and the folder it led to is left alone.

Windows has no `fork`, so a Python entry that forks on Linux starts new processes instead:
mutmut runs each mutant's tests in a Python process of its own, and AIDE's worker for its
model's code is spawned. Haskap's grant guard leaves AIDE's process openable by that worker, as a
forked worker on Linux has a copy of its memory. Files an entry would have linked into place on
Linux (PDFMathTranslate's pinned fonts, layout model and Argos packages) are copied, because a
link needs Developer Mode; PDFMathTranslate's API runs its Celery worker with Celery's solo
pool, since its default pool does not run on Windows.

Skill packs whose tools have Windows builds name Windows too: Claude SEO, Claude Skills,
Cloudflare Security Audit, Modern Web Guidance, Sentry Skills, UI/UX Pro Max, PPT Master and
Claude Code Game Studios, beside the Markdown-only packs. Their hosts run commands in Windows
PowerShell, so a pack's tool is its Windows build (`node.exe`, `uv.exe`, `gh.exe`, Chrome
Headless Shell's win64 build, each pinned by sha256), or a `.cmd` launcher for a Node script:
Node's own `npm.cmd` and `npx.cmd`, and Modern Web Guidance's `npx.cmd`, written at install,
which turns its documented `npx -y modern-web-guidance@latest ...` into the pinned CLI with no
network. A pack's MCP server starts the same builds. A pack's Python environment has
`python3.exe` beside `python.exe`, the name its scripts are run by, and its Python writes UTF-8
(`PYTHONUTF8=1`), as in a Linux jail. Claude Code Game Studios' scripts are bash scripts: it is
given the pinned BusyBox as `bash.exe`, which runs them (and a `#!` script they start) as its
POSIX shell. A pack's plugin hooks are POSIX shell too: on Windows each runs as a PowerShell
line that starts Haskap's check (`adapters/_shared/injail/windows_hook_check.py`, on Haskap's own
Python), which asks Haskap's safety check first, as on Linux, and, once allowed, runs the hook's
line in the pinned BusyBox's `sh` (refused, with nothing run, if BusyBox is not installed). The
line comes to it base64-encoded, as Windows PowerShell 5.1 drops the double quotes of a
program's argument, with the plugin's folder as `CLAUDE_PLUGIN_ROOT` when Claude Code gives the
hook none. A pack whose hook scripts need a real bash (Academic Research Skills' start-up
announce uses `[[ =~ ]]` and `BASH_REMATCH`, which BusyBox's bash applet has not) pins MSYS2's
bash, its runtime and the few coreutils the scripts call, by sha256 (its `pack.platform_tools`
windows-x64 `bash`): the line's `bash` then runs that program, in the same jail, never outside
it. The hook's shell finds Haskap's own Python as `python`, last on its `PATH`, as a Linux jail
has `/usr/bin/python3`: Academic Research Skills' write-scope guard is a Python script its hook
starts, and with no Python found it lets every write through. A pack's Ruby scripts (RubyGems' `gem`, Bundler's `bundle`) run on the pack's own Ruby. A build an
install runs from source (Modern Web Guidance's launchers) runs in Windows' sandbox too, with no
network.

Godogen names Windows x64 too: Godot 4.7.2 and its .NET build, the .NET 9 SDK, Rust 1.99.1's
windows-gnu toolchain (which links with its own MinGW linker, so Bevy builds with no Visual
Studio), Node.js and the Chrome Headless Shell for its three.js and Babylon.js targets, FFmpeg,
ImageMagick's portable build (published only as a 7z archive, which the pinned 7-Zip unpacks in
Windows' sandbox, as it does an NSIS installer) and Tripo's CLI, each that project's own Windows
build by its sha256. Its publisher, `publish.sh`, runs in the pinned BusyBox as `bash`, with
Haskap's own `rsync` (`adapters/godogen_adapter/shim/rsync.py`: the folder copy that script asks
for, and nothing else), which neither Windows nor BusyBox has. Its asset generation uses the paid
APIs there, as upstream sets it up without a godogen_assets checkout: godogen_assets' local
generators, their environments and the programs they fetch are Linux's alone, so on Windows
they are not offered.

A brief names every folder with forward slashes on Windows, so a command in it works in BusyBox's
shell, PowerShell and JavaScript alike.

A Windows jail has no network of its own, so for an entry that reads the public web its Python
programs look each name up through Haskap's way out and connect through it, with no proxy
setting, as a Linux jail's transparent way out carries them; the gate checks each look-up and
connection as on Linux. Claude SEO's own scripts, which refuse a proxy at a loopback address,
crawl a site this way. A program that is not Python and ignores its proxy variables still
reaches nothing, unless its entry has its calls carried as SteamCMD's are.

Some skill packs name Windows x64 with each program as its project builds it for Windows,
and leave out what has no Windows build they can use:

- Spec Kit sets up a working copy (`specify init`) and runs its workflows. Its review gates
  ask on a terminal, which on Linux and macOS is a pseudo-terminal of its own; Windows has
  none, so there its workflow reads its gates' choices from a stand-in for one inside its
  process, and each gate is asked of you as on Linux. Its steps' agents run through Haskap's
  wrappers, each a program (`claude.exe`, `codex.exe`) whose lines run in the pinned BusyBox
  sh; the programs it starts itself get no grant token, and its own process is one no other
  process of its AppContainer may open.
- Knowledge Work runs its Python (scvi-tools' layer included, on PyTorch's CPU build), Java 17
  (Temurin's Windows build) and its PDF viewer's Node; not Nextflow, whose launcher is a bash
  script and which needs WSL on Windows.
- PM Claude Skills runs its skills' scripts on Node's Windows build.
- Anthropic Skills runs Node (with its packages, which `require()` finds from any script:
  on Windows a copy of them is in Node's global folder, where Linux has a link), pandoc,
  qpdf's MinGW build, poppler-windows, Playwright's headless Chrome and Tesseract (taken out
  of the Tesseract project's installer by the pinned 7-Zip, never run, with the same pinned
  English and orientation data as on Linux); not LibreOffice, which publishes Windows builds
  only as an MSI installer, so those steps say it is not there, as on a Mac. Its skill-creator
  runs its `claude -p` on the pinned Claude Code in the same sandbox, as on Linux.
- Trail of Bits Skills runs 93 of its 97 skills on each tool's own Windows build: Rust's
  windows-gnu toolchain with its MinGW linker, Go, Temurin's JDK, the .NET SDK, Node.js,
  RubyInstaller's Ruby (published only as a 7z archive, which the pinned 7-Zip unpacks), Lean,
  Foundry, Echidna, YARA-X, the GitHub CLI, CMake, Ninja and ProVerif's Windows build, beside
  llvm-mingw for C and C++: LLVM's Clang, clang-tidy, clang-format, LLD and LLDB with libFuzzer,
  AddressSanitizer and UndefinedBehaviorSanitizer and MinGW-w64's free C library, and GNU Make
  as `make`. LLVM's own Windows build is not used, because its Clang builds against Microsoft's
  C library and SDK, which come only with Visual Studio. The pinned BusyBox is its `bash` and
  `sh`. Not on Windows: AFL++ (no Windows build), Valgrind and the container daemon (rootless
  Podman, Linux's), so its aflpp, atheris, ossfuzz and ruzzy skills are not offered there, and
  devcontainer-setup writes a dev container without trying it. Once this PC's Linux VM is set up
  (below), the whole pack runs there instead, as on Linux: all 97 skills and the container
  daemon.
- Scientific Writer runs TeX from TinyTeX's Windows build of the same release (its programs
  as `.exe` files; `latexmk`, `texcount` and the other script programs on the Perl TeX Live
  ships for Windows), the same added poster and slide packages, and poppler-windows'
  `pdftoppm`.
- Scientific Skills runs the same TeX and `pdftoppm` as Scientific Writer, uv, pz and Node's
  Windows builds, its main scientific environment (PyTorch's Windows CPU build) and 38 of its
  other environments, each hash-locked for Windows as well; its brief names their programs in
  `Scripts\` with `.exe` (`{bin}` and `{exe}`), and nothing is preloaded into them (a Windows
  package finds its own DLLs). Not offered there, each for want of a Windows build: pysam,
  deeptools and geniml (htslib, pyBigWig and BiocPy's iranges publish none), cellxgene-census
  and pytdc (TileDB-SOMA has no Windows build), mageck (its setup runs `make` and installs
  Linux programs), pathml (its Java bridge is built against a Linux JDK), omero-integration
  (Glencoe's IcePy wheel is Linux's), diffdock, pufferlib and relion (Linux builds and
  archives), nextflow (a bash launcher, needing WSL) and pacsomatic, qiime2-amplicon,
  cellprofiler and tiledbvcf (container images). Latch runs without `latch register`, which
  builds a container. Once this PC's Linux VM is set up (below), Scientific Skills runs there
  instead, with all of these.

Pandoc writes PDFs on Windows x64 with every engine it has on a Mac: `pdflatex` (its default),
`xelatex`, `lualatex` and `latexmk` from TinyTeX's Windows build of the same release (its .zip,
its programs as `.exe` files, `latexmk` on the Perl TeX Live ships for Windows) with the same
added TeX packages, and `typst` from Typst's own Windows build, each pinned by its sha256 and
found on pandoc's PATH by its name. Each program they start is checked before it runs, and what
TeX makes as it runs (its font caches, fonts drawn at a size) goes to the run's own home, never
its read-only installation. As on a Mac, TinyTeX's formats are used as it ships them, with
hyphenation patterns for English and French only and no Type 1 fonts for Cyrillic and Greek
(Haskap configures those by a build on Linux); a LaTeX PDF of other languages says so in its
outcome, and a Typst PDF is not affected. librsvg publishes no Windows build, so, as on a Mac,
the SVG pictures of a LaTeX PDF are not made PDF first; Typst reads SVG pictures itself.

A checkout in OneDrive works. OneDrive and the virus scanner read new files before letting
them be moved, so Haskap waits for them (up to a minute for a folder) rather than failing.

An install makes its files in a private staging folder (Python's `tempfile.mkdtemp`, whose
access list passes nothing on). When it moves an installation, a toolchain, or a pinned data
file of the shared data store into place, Haskap makes it take its access list from the
folder it now sits in, so the sandbox's grants on that folder reach it.

Bernstein runs on Windows x64. It finds its agents' wrappers on its PATH as `.exe` programs,
runs the person's test command in the pinned BusyBox's sh (in place of `/bin/sh`), and uses
your PC's git. Its task server listens on a free loopback port, since a jail's loopback ports
are your PC's. On Linux an agent's wrapper reads the run's grant from Bernstein's own process
through `/proc`, as Bernstein gives its agents an environment of its own; no process of a
Windows jail can read another's start environment, so there Bernstein lets the grant's one
variable through to its agents and closes its own process to every other process of the jail.
The commands its agents run still never get it. It lets through the variables naming where the
jail has Haskap's command check and request meter too, which on Linux sit in the jail's `/run`
(a Windows jail has none), so its Claude Code agents are checked and counted as there. At your
request limit on the Claude plan its watch ends its agents with everything they started, since
Windows has no process groups, and keeps what they made.

Ralph Orchestrator runs on Windows x64, though its project publishes no Windows build ("Windows
excluded: Ralph requires Unix PTY and signal handling"). Haskap builds the pinned commit's
source, unmodified, as the entry installs: in Windows' sandbox with no network, with Rust
1.100.0's own windows-gnu toolchain (rustc, cargo, its standard library and rust-mingw, its
MinGW linker, so no Visual Studio and no admin), the pinned Zig as the C compiler of ring's C
code, and the 531 crates its Cargo.lock names, each pinned by the checksum the lock records,
read from a vendored folder (`--locked --offline`, one job at a time). Ralph's own code is
compiled with its Unix parts in, and Haskap's Windows stand-ins
(`adapters/ralph_orchestrator_adapter/windows/`) give its crates the Unix calls they make,
done with Windows' own: file locks (its task list, memories and loop lock) are byte-range
locks, as flock leaves the file readable; a process group is its leader's process tree; a
signal reaches a Ralph process that listens for it (`ralph loops stop`, its SIGHUP and SIGTERM
handling) and ends any other with the signal in its exit status; a worktree's links to the
main loop's memories, specs and tasks are junctions or hard links when Windows allows no
symbolic link. Its agents run in a ConPTY where Ralph asks for a terminal. The import
libraries for the Windows functions its crates link by name (raw-dylib) are made by
rust-mingw's own dlltool, assembling with the pinned Zig, so that MinGW's linker binds every
one; Haskap runs it in a short folder, as Cargo's build tree lies past the 260 characters it
can open. Once ralph.exe is built, the toolchain, crates and source are removed, by a small program
of Haskap's that reaches files past Windows' 260-character path limit (the build needs about
2.5 GB while it runs and takes about half an hour on a laptop). Its jail is given your PC's
git, which its loops and worktrees run, and the review's working copy is a junction to your
project.

mini-swe-agent runs on Windows x64. The commands it runs (it runs them with `shell=True`, which
is cmd.exe on Windows) run in the pinned BusyBox's sh, as on Linux they run in `/bin/sh`, each
checked first. Its prompts, which need a console on Windows, read end of input as they do
anywhere without a terminal. Its inspector runs in ttyd's own Windows build of the same release
(1.7.7, pinned by sha256), a terminal served on the jail's loopback and opened from the run's
page, as mutmut's browse view is. jless,
which the inspector opens a step in, has no Windows build: the inspector says it is not
installed, as on Linux arm64. Its SWE-bench entry points need Haskap's container daemon, which
Windows does not have without WSL.

Qwen Code and Kimi CLI run on Windows in the same sandbox, each with Haskap's check before every
command and its connection's grant kept from every program it starts:

- Qwen Code runs on its pinned Windows Node. Haskap starts its bundled CLI directly, as its
  launcher would, because the launcher would start it as a second program. Its commands run
  in Windows PowerShell (its own choice when `ComSpec` names PowerShell). Haskap's Node preload
  also removes the variables `HASKAP_CLIENT_ONLY` names from every program Node starts,
  because Qwen Code does not remove its key from its commands itself.
- Kimi CLI runs on its own Python environment. Packages without a Windows wheel are built
  from source in the sandbox with no network. Its shell, which needs Git Bash on Windows, is
  Haskap's BusyBox, named as `bash.exe` in its `KIMI_CLI_GIT_BASH_PATH`. Its hooks run in
  `cmd.exe`. Haskap's grant guard gives its MCP servers their values from its environment,
  because the sandbox rewrites the places an environment names but never a file. Python's
  asyncio names its pipes where the sandbox does not let a program make one, so in the sandbox
  Haskap has it name them under the sandbox's own `\\.\pipe\LOCAL\`.

Gemini CLI, Qwen Code, GitHub Copilot CLI and Codex are given a project's own settings on
Windows as on Linux: its MCP servers start through Haskap's checked server, and its hooks and
tool commands run through Haskap's checked PowerShell, the shell each runs them in on Windows
(PowerShell 7 for Copilot CLI). Codex starts no MCP server over standard input in Windows'
sandbox, so Haskap serves a project's servers to it over HTTP, as it serves Haskap's own. Each
line is checked before it runs, and none of them gets the run's grant.

Syft's `attest` runs on Windows as on Linux: syft finds Haskap's `cosign` first, which asks
you before anything is signed or pushed, and runs the pinned cosign only on your yes, with your
key from your Library and its password from your cosign-key account. On Windows that `cosign`
is `cosign.exe`, a program of Haskap's pinned launcher running the same question on Haskap's
own Python, which reaches the run's question socket through Winsock's Unix sockets. The pinned
cosign is the project's own `cosign-windows-amd64.exe` (v3.1.4, checked by sha256 and size,
fetched the first time a run attests). It runs from where it was fetched, read-only in the
sandbox, instead of being copied into each run. Its pushes, Sigstore's TUF repository and a
key service go through the sandbox's proxy, which cosign honours. Cosign has no Windows on Arm
build, so Windows on Arm runs the x64 one through its x64 emulation.

Roo Code CLI runs on Windows x64 too, although Roo Code publishes no Windows build (its
releases have Linux and macOS tarballs only, and its `install.sh` refuses Windows). Its
tarballs differ only in ripgrep: the CLI's bundle and the Roo Code extension's are the same
bytes in each. So Haskap installs that JavaScript from the linux-x64 tarball, unmodified, on
the pinned Node's Windows zip, with ripgrep's own Windows build of the release Roo Code's
`@vscode/ripgrep` pins (15.0.0) as `rg.exe`, where the extension looks for it. Each is pinned
by sha256 and size. In the sandbox:

- Haskap starts its bundle (`lib/index.js`) as its launcher would, with the variables the
  launcher sets. The launcher (`bin/roo`) imports the bundle by a path, which Node on Windows
  cannot import, so it cannot start there.
- Its commands run in Windows PowerShell through Haskap's checked PowerShell, its
  `--terminal-shell`. `ComSpec` names Windows PowerShell, so Roo Code's prompt tells the model
  that is its shell. Haskap's Node preload keeps the run's grant out of every program it starts.
- After each command, Roo Code lists the command's processes with `wmic`, and stops if it
  cannot start it. Windows 11 has no WMIC from 24H2 on, so Haskap puts a `wmic.exe` of its own
  on Roo Code's `PATH` that answers that one query as WMIC does, from the process list Windows
  gives the sandbox.
- Roo Code starts every MCP server as `cmd.exe /c <command>` on Windows, and `cmd.exe` in the
  sandbox starts a program only by the name `PATH` finds it under. Haskap's own servers are
  programs of Haskap's in a read-only folder on its `PATH`, named by name, and a project's own
  servers start through Haskap's checked server the same way, their lines run in BusyBox's sh.
  A project server's line is checked before it runs and gets no grant, but the programs the
  server starts are not each checked as they start, as they are on Linux: Windows has no way
  to mark a server's processes for the check alone.
  Values that name a place in the sandbox (Haskap's servers' values, the safety check's socket)
  are given as variables that Roo Code expands (`${env:NAME}`), since the sandbox rewrites
  places in an environment but never in a file.
- A project's custom tools are checked as they are on Linux. Haskap's preload in Roo Code's
  process asks the check through the system Python, because Node reaches no Unix socket on
  Windows, and the bundler of a `.ts` tool runs through Haskap's checked shell.
- The project's `.roo/tools` (and `.roo/mcp.json` when it is not a file) are made first when
  they are not there, as bubblewrap makes them on Linux, because the sandbox can deny only a
  place that exists. A `.roo` that is a junction is refused, as a link is.
- Its git is the one Haskap runs (this PC's Git for Windows, or Haskap's own MinGit where there is
  none), read-only, on its `PATH`. The fsmonitor and other
  hooks a repository names run in that git's own sh, which ends at once in the sandbox.

GitHub Copilot CLI's extensions run on Windows too, with each file of their code checked as it
loads. On Linux each extension's process also gets a Landlock domain of its own; Windows has no
Landlock, but there the CLI's process, which holds the grant, is closed to every other process
in the sandbox. A trusted pi project's packages are installed in the sandbox before pi starts,
as on Linux, with git from your PC.

## What runs in Linux: this PC's Linux VM

Some entries run in a small Debian 13 VM of Haskap's own instead of on Windows itself:

- **Those with no Windows build.** jcode (it starts its commands through `cmd.exe` itself, where
  Haskap could not keep the run's grant from them), Gas City (its project publishes no Windows
  build, its `gc` locks files with `flock`, and its sessions run in tmux; Windows has neither) and
  Rust Anything (its project supports only Microsoft's own linker there, which Haskap may not give).
  Any later entry with a Linux build and no Windows one does the same, by itself.
- **Those that run Linux container images**: Strix, AI Scientist v3 and Penpot, and once the VM is
  set up the skill packs whose skills run containers, such as Scientific Skills' pacsomatic,
  qiime2-amplicon, cellprofiler and tiledbvcf, and Trail of Bits' ossfuzz and the container steps
  of devcontainer-setup, trailmark and codeql.

Set the VM up in Settings, Machines (or `harness machines vm set-up`); nothing is downloaded before
that, and until then such an entry's card says so in place of Install. No administrator rights are
needed either way. Once it is set up there is nothing to install on Windows for an entry without a
Windows build: its Linux build is installed in the VM the first time it runs. A skill pack is
installed there with its host agent, and an orchestrator with the agent it starts. A licence you
accepted and the optional data you turned on on this PC hold there too, but not data downloaded
with an account of yours, whose key stays on this PC. An entry that needs a GPU never goes there,
because the VM has none.

Once it is set up, the VM also runs an entry whose version Haskap has not checked on Windows yet
(its Windows parts were made for an earlier one), and one that Windows' own sandbox cannot hold at
the moment, for example when its checks fail after a Windows update. Without the VM, an entry not
checked yet runs on Windows as before; its card and the run say so.

- **WSL 2**, where Windows has it on: Haskap imports a WSL distribution of its own
  (`haskap-vm-…`) from a pinned Debian root file system (`wsl --import`), with its packages from
  Debian's archive as it was on the pinned date. Your own distributions, your default one and
  your `.wslconfig` are never used or changed, and Haskap stops only its own distribution
  (`wsl --terminate`, never `wsl --shutdown`). It mounts none of your drives and runs no Windows
  program (its `/etc/wsl.conf` turns automount and interop off), and no Windows variable is
  passed into it. Its memory and cores are held to the VM's settings by its own systemd (limits on
  the slice everything of Haskap's runs in there), so your `.wslconfig` stays as it is.
- **QEMU**, on a PC without WSL 2: a pinned QEMU for Windows (its files taken out of the
  installer by the pinned 7-Zip in Windows' sandbox; the installer is never run) emulates the
  pinned Debian cloud image in software, with the memory and cores you set. This works on any
  x64 PC, but it is much slower than WSL 2. Haskap reaches it only over SSH on this PC's
  loopback, with a key and a host key made for it alone, and the guest refuses this PC's own
  address.

Inside the VM each run is checked and jailed by Haskap's own Linux code, exactly as on a Linux
PC: the bubblewrap jail, the container engine or Podman in their own sandboxes, the way out
(every connection of the entry and of its containers through Haskap's gate, recorded), the
memory limit, the risky-command check and the approval. The run itself stays on Windows: its
model grant, its spending and request limits, the checks and your answers are all here, and the
VM reaches them only through the run's own sockets, carried over `wsl.exe`'s (or SSH's) standard
input and output, never a network port. The accounts you connected go as they go to any machine: its
jail there holds a placeholder for each key, and the run's key gate on this PC puts the key in each
request to that service; a key Haskap cannot put in for it is left out, and the run says so. An entry
that would carry a plan's own sign-in is refused there: use another connection. No folder of your PC is shared with the VM: the run's
places are copied there and back, each checked by its digest. If the VM or any of these controls
cannot be set up, the run does not start.

The VM starts when such an entry runs and stops five minutes after the last one, and when
Haskap quits. Runs that go on at the same time share it, and it stays for them whichever run
started it or is stopped; one that still runs when you quit Haskap keeps it (afterwards WSL ends
it, and QEMU's guest powers itself off after 15 minutes with no connection). New memory and cores
apply the next time it starts, which is the next run once nothing uses it. Settings, Machines shows its state, disk use, memory and cores (by default 2 GB
and 2 cores) and lets you stop or remove it; `harness machines vm settings --backend qemu`
chooses QEMU even where WSL 2 is there.

`HASKAP_REAL_WINDOWS_VM=1 HASKAP_LIVE_PROVIDER_TESTS=1` with
`tests/machines/test_real_windows_vm.py` sets one up for real in a scratch data folder and
removes it afterwards (`HASKAP_REAL_WINDOWS_VM_BACKEND=qemu` for QEMU). On WSL 2.7.13 under
Windows 11 it first passed on 2026-12-18: set up in about two and a half minutes, 520 MB of
disk, a socket round trip over the link in under a second. QEMU passed on 2026-12-19 with
1 GB and one core: set up in about nine minutes, about 930 MB of disk, its first catalog
entry installed there in about three minutes. `tests/machines/test_real_vm_sharing.py`, with the
same variables, checks that several of Haskap's programs share one.

## Running an entry on a saved Linux machine

A saved machine reached by SSH alone (added without Incus) runs an entry from Windows the way
this PC's Linux VM does. Haskap on Windows installs entries for Windows, so their installation
is never sent; instead Haskap's own Linux side is set up on the machine, in its user's home
(`~/.cache/haskap-remote/linux`: a copy of Haskap's source without your data, settings or keys,
the pinned uv checked against its sha256, Python 3.12 and Haskap's small environment pinned by
hash), and nothing there needs root. That side installs the entry there as pinned (its Linux
build), its adapter prepares it, and Haskap's broker there starts it in its bubblewrap jail.
The run itself stays on this PC: its grant on the model proxy, the command check, your
answers and its records. The run's folders are sent there checked by digest and brought back
when it ends, and its service sockets are reached from there only through the one SSH session,
made by Windows' own OpenSSH client with the machine's pinned host key (never trusted on first
use). Only the run's grant crosses: an entry that would carry the plan's own sign-in is refused
there, and the accounts you connected go as they go to any machine: its jail there holds a
placeholder for each key whose service Haskap stands in for, the run's key gate on this PC puts
the key in each request to that service, and every key is taken out of what is sent (and put
back, only where it was, in what comes back). A machine whose steps run in Incus is refused from
Windows. Adding a machine needs no Ansible when it was made from Haskap's cloud-init
snippet (`harness machines new --without-incus`, then `harness machines add
haskap-steps@ADDRESS --without-incus --prepared`); setting up an existing one runs the pinned Ansible,
which does not run on Windows.

An entry whose appliance needs a real Docker (ARTEX) runs the same way on a saved machine that has
Docker Engine, with the machine's user in its `docker` group (make the machine with `harness
machines new --without-incus --appliances`). Haskap's broker on the machine pulls the appliance's
pinned images there by digest and binds that Docker's socket into the launcher's jail. The
appliance's containers reach the run's model proxy only through the run's way out. This is the
same as when the run comes from a Linux PC. Its source is fetched and checked against its pin on
the machine, so this PC never needs a copy. Its Catalog card offers no Install on Windows and says
"Installed on its machine at its first run": nothing of it is installed or fetched on this PC, so
Windows Defender's quarantine of one proof-of-concept file in its source never stops it. This PC's
own Linux VM has no Docker for it, just as a Linux PC's own VM has none.

## What does not work on Windows yet

- ARTEX on this PC itself: its appliance needs a real Docker, so it runs on a Linux machine you add
  ([above](#running-an-entry-on-a-saved-linux-machine)).
- An entry that runs only in this PC's Linux VM on a PC where that VM cannot be set up (Windows on
  Arm: its Debian is pinned for x64). Its card says so.
- Voice input and voice calls on Windows on ARM (ONNX Runtime 1.23.2, which the voice call's
  end-of-turn model runs on, has no wheel for it), and tool search's model there (PyTorch's
  CPU build is pinned for x64). On x64 all three work.

## The desktop app

The Windows installer carries everything Haskap needs to run: Python 3.12
(python-build-standalone's build, pinned by sha256 in `config/toolchains.yaml` as
`python_runtime`) with every package of `requirements.lock` installed in it, each checked
against its hash. Nobody installs Python, Docker, WSL or a virtual machine first. The app
starts Haskap as a process of your own on that Python, and agents run in Windows' sandbox as
described above. You need Windows 10 (version 1809) or later, or Windows 11; no administrator
rights.

As it starts, the app installs what Haskap needs on this PC and lacks, while it already serves
its window: Haskap's own git (MinGit, as [above](#installing-from-a-checkout)) where this PC has
no Git for Windows 2.45.1 or later, and BusyBox, the shell commands in Haskap's workspace run
in. Each download is checked against its pinned sha256, as setup checks it; the startup log
(**Backend > Startup and requirements**, **Startup details**) shows each one, and the next start
tries again if one did not finish. The model clients, Chrome and catalog entries are never
downloaded unasked.

The first start opens the setup page with a setup link that works for two hours. If it
has expired, quit the app and open it again for a fresh one: **Backend > Start / reconnect**
reconnects to the running backend and its first link.

The sandbox is checked at every start. If a check fails, agent commands stay off and chat
still works; **Backend > Check backend sandbox** shows each check.
`HASKAP_NATIVE_WORKFLOWS=0` turns agent runs off.

**Account > Sign in to Claude in Terminal…** opens a console window that runs the pinned Claude
Code's own sign-in (`claude auth login --claudeai`) in the folder Haskap's Claude sessions use,
as the Docker backend's item does in its container. Paste the code Anthropic's page shows at
Claude Code's prompt there; Haskap never sees it.

The ARM64 installer carries the x64 build of Python and the x64 packages, because
cryptography, fastuuid, litellm and tiktoken publish no Windows on Arm build. Windows 11 on Arm
runs them through its own x64 emulation, so the ARM64 package needs Windows 11.

The installer's Python and packages are staged by `desktop/electron/stage_runtime.py
--windows-runtime win32-x64|win32-arm64` (what `node build.cjs windows` runs), with a
`RUNTIME-MANIFEST.json` that records every file's sha256. The app checks the interpreter
against it at every start, and the whole runtime is checked once more when the package is made.

The earlier Docker backend, which runs Haskap's Linux backend in Docker Desktop's Linux engine,
is still there if you ask for it:

```powershell
$env:HASKAP_DESKTOP_BACKEND = "docker"
```

## Building the installer

From a checkout, on Windows, one command builds the installer for this PC's architecture and
prints where it is:

```powershell
make exe
```

or, on a PC without make (Git Bash has none of its own):

```powershell
powershell -ExecutionPolicy Bypass -File desktop\windows\build_exe.ps1
```

`make exe ARCH=arm64` (or `build_exe.ps1 arm64`) builds the other architecture's. Before it
builds, it sets up what the build needs and this PC lacks, and only that: Python 3.12 (through the
Python install manager) and `.venv` with the logo renderer the icons are drawn with (resvg-py and
Pillow, each checked against its hash in `requirements.lock`), the build's pinned npm packages
(`npm ci`), Rust (rustup, for this user, with winget) for Haskap's native helpers, and the MSVC C++
build tools Rust links with (Visual Studio 2022 Build Tools, with winget: several GB, and Windows
asks for an administrator's approval). It needs Node 22.18 or later and stops if it is missing.
`-NoInstall` lists what is missing and installs nothing. These are for building only: the
installed app needs none of them.

The installer is written to `desktop\electron\dist\Haskap-<version>-win-<arch>.exe`. It is not
signed, so SmartScreen may ask before it runs (**More info**, **Run anyway**).

## Checking it on your PC

From a Haskap checkout, with Python 3.12:

```powershell
py -3.12 scripts\windows_check.py
```

It needs no administrator rights, undoes everything it changes, and prints one line per
check. It exits 0 only when all of them pass. Please report the output in an issue,
whether it passes or fails.
