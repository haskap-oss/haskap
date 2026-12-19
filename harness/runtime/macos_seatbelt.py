# harness/runtime/macos_seatbelt.py
# Purpose: Fail-closed macOS child confinement: deny-by-default Seatbelt policies applied before any workspace code starts.
# Used by: harness.entries.broker, harness.entries.needs, harness.runtime.browser_relay,
#   harness.runtime.confine, harness.runtime.confine_check, harness.runtime.macos_jail and 9 other
#   modules.

"""Native, fail-closed macOS child confinement (stdlib-only before exec).

Policies deny by default and are applied by Apple's sandbox-exec before any
workspace code starts. This deprecated OS interface is tested rather than
assumed present; callers must not substitute an unsandboxed command on failure.
"""

from __future__ import annotations

import functools
import ipaddress
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
HERE = Path(__file__).resolve()


# Applied to every untrusted child policy (see profile()). Verified per path,
# as real kernel outcomes, by CONTROL_CODE's host_* controls.
PROCESS_INFO_RULES = [
    "(deny process-info*)",
    "(allow process-info* (target self))",
    # "kern.procargs" (prefix: the kernel names the request with its pid)
    # covers KERN_PROCARGS2 and KERN_PROCARGS; "kern.proc." the process
    # tables. Neither sysctl deny takes effect without the process-info deny.
    '(deny sysctl-read (sysctl-name-prefix "kern.proc.") (sysctl-name-prefix "kern.procargs"))',
]


# Added only to the policy of a tool that runs the signature-verified Google Chrome headless
# (profile(chrome=True): the browser relay), never to every tool,
# never to a trusted outer worker. Each was found by removing it from a working policy on
# macOS 27.0.1 (Apple Silicon, Chrome 156) and watching Chrome fail; the Sandbox log reports
# nothing for sandbox-exec children here, so the evidence is Chrome's own output and crash
# reports. Chrome runs with --no-sandbox inside this policy: Darwin's Seatbelt does not nest,
# so Chrome's helpers cannot apply their own profile ("sandbox initialization failed:
# Operation not permitted", then the GPU process exits and the browser aborts); this policy is
# the confinement for every Chrome process instead. The DevTools connection is a pipe (no TCP
# listener) and MAC_CHROMIUM_TMPDIR must name a folder inside a writable grant.
# setsid under the Chrome policy (and only there): Google Chrome's Crashpad handler is started by
# a forked child that calls setsid() and aborts when it fails (crashpad
# util/posix/spawn_subprocess.cc, with no option to skip it, and --disable-breakpad and
# --disable-crash-reporter do not stop the branded Mac Chrome starting it). With setsid denied,
# Chrome on Intel (macos-15-intel) logged "setsid: Operation not permitted" and died with
# SIGSEGV. A process that leaves its group this way is still under the policy and its mark
# (policy_mark), which is what finds and ends every process of a launch, as it does for one
# posix_spawned with SETSID; setpgid stays denied. The Chrome probe expects it
# (EXPECTED_CHROME_CONTROLS).
CHROME_SETSID = True
CHROME_MACH_SERVICES = (
    # LaunchServices check-in: HIServices' RegisterApplication (TransformProcessType at
    # browser start) aborts the browser with SIGABRT without it. Opening apps or URLs
    # stays refused: LaunchServices asks the kernel for the caller's "lsopen" operation,
    # which "(deny default)" denies (checked by the tests).
    "com.apple.coreservices.launchservicesd",
)
# Chrome's own per-process Mach rendezvous: the browser checks in
# "com.google.Chrome.MachPortRendezvousServer.<its pid>" (bootstrap_check_in; FATAL without
# it) and every helper looks up its parent's (without it the helpers end and the browser
# never answers). The server hands ports only to child pids it launched itself, so another
# Chrome's server gives a confined tool nothing; the residual effect of the register grant
# is that a tool could occupy a future pid's name and make that one Chrome start fail.
CHROME_RENDEZVOUS_PREFIX = "com.google.Chrome.MachPortRendezvousServer."
# Crashpad's handshake with the handler process it starts: the browser checks in
# "org.chromium.crashpad.child_port_handshake.<pid>.<tid>.<random>" (crashpad
# util/mach/child_port_handshake.cc, BootstrapCheckIn) and the handler looks it up to hand its
# port back. Denied, Chrome on Intel Macs (macos-15-intel, GitHub Actions, 2026-12-11) logged
# "bootstrap_check_in org.chromium.crashpad.child_port_handshake...: Permission denied (1100)"
# and died with SIGSEGV; Apple silicon went on without its crash handler. Like the rendezvous
# name, the residual effect is that a tool could occupy a future name and make one Chrome start
# fail.
CHROME_CRASHPAD_PREFIX = "org.chromium.crashpad.child_port_handshake."
# profile(chrome=CHROME_WEBGL), for a tool that draws with WebGL: WebGL through SwiftShader (its
# --use-angle=swiftshader flags) needs IOSurface, the shared pixel buffers Chrome's GPU and
# renderer processes exchange; without it WebGL has no context and even a screenshot fails.
# Only that user client class: no GPU device (AGX), display or HID clients.
CHROME_WEBGL = "webgl"
CHROME_WEBGL_RULE = '(allow iokit-open-user-client (iokit-user-client-class "IOSurfaceRootUserClient"))'


# Returns the Chrome grants for a policy whose writable places are writes (real paths): the
# Mach services above, Chrome's rendezvous and Crashpad handshake names, and binding Unix sockets only inside the
# writable places (Chrome's ProcessSingleton socket in MAC_CHROMIUM_TMPDIR; without it Chrome
# exits with code 21); with webgl also CHROME_WEBGL_RULE. Nothing else: no WindowServer,
# preferences, font server, other IOKit, shared memory, network or process information
# (PROCESS_INFO_RULES still apply).
def chrome_rules(writes, webgl=False):
    if not writes:
        raise ValueError("the Chrome grants need a writable place for Chrome's socket")
    lines = [
        "(allow mach-lookup "
        + " ".join("(global-name " + json.dumps(n) + ")" for n in CHROME_MACH_SERVICES)
        + ")",
        "(allow mach-register (global-name-prefix " + json.dumps(CHROME_RENDEZVOUS_PREFIX) + "))",
        "(allow mach-lookup (global-name-prefix " + json.dumps(CHROME_RENDEZVOUS_PREFIX) + "))",
        "(allow mach-register (global-name-prefix " + json.dumps(CHROME_CRASHPAD_PREFIX) + "))",
        "(allow mach-lookup (global-name-prefix " + json.dumps(CHROME_CRASHPAD_PREFIX) + "))",
    ]
    for grant in writes:
        lines.append("(allow network-bind (local unix-socket " + _path(grant) + "))")
    if webgl:
        lines.append(CHROME_WEBGL_RULE)
    return lines


# The one server policy that may accept connections: the Kimi Code CLI's ``kimi web``
# (harness.subscription.kimi_macos), never an agent tool, Chrome or a trusted outer worker.
# Seatbelt cannot limit a listener to loopback: ``(local tcp "localhost:PORT")`` matches the
# port only, so a policy granting network-bind or network-inbound for a port lets the process
# bind 0.0.0.0 (every interface) on it and accept connections from the LAN (measured on
# macOS 27.0.1: a bind to 0.0.0.0 succeeded and a connection to the Mac's LAN address was
# accepted; "host must be * or localhost" refuses an IP in the filter). So the confined
# server binds nothing. The trusted parent binds and listens on 127.0.0.1:PORT itself and
# hands the listening socket over as an inherited descriptor (``command``'s
# ``inherited_listener``; the supervisor checks it is a listening loopback TCP socket on
# that port). The policy then allows only listen/accept on that local port and denies
# every bind: without the deny, the network-inbound grant alone let a bind to 0.0.0.0:PORT
# through (measured). Re-listen and accept on the inherited socket work; any bind (any
# address, any port, IPv4 or IPv6) and a listen on an unbound socket are refused. Checked
# by kimi_macos.probe as real kernel outcomes.
def inherited_listener_rules(port):
    port = int(port)
    if not 0 < port < 65536:
        raise ValueError("the inherited listener needs an explicit TCP port")
    return [
        "(allow network-inbound (local tcp " + json.dumps("localhost:" + str(port)) + "))",
        "(deny network-bind)",
    ]


# A policy's mark: what finds every process it confines from outside, even one that left the
# launch's process group. Seatbelt denies setsid and setpgid (syscalls 147 and 82) but not
# posix_spawn's SETSID and SETPGROUP flags, and nothing denies those without denying
# posix_spawn itself; a child spawned with either is out of the group and, once its parent
# exits, out of every parent-pid walk. The policy is still its own: inherited, and never
# dropped or changed by the process it confines. So each marked policy denies reading
# MARK_PROBE and allows reading MARK_PREFIX + its mark (32 random hex digits); the trusted side
# asks the kernel (sandbox_check) which processes of this user answer both that way
# (harness.runtime.macos_process.jail_members, which names the same paths). sandbox_check
# answers "denied" for a path that does not exist (measured on macOS 27), so both are real,
# empty files of this user's own (MARK_DIR, 0700, made by new_mark), named by their resolved
# path; each grant opens one empty file and nothing else.
# The home is the account's from the password database. Inside a jail that database cannot be
# asked (the outer and tool policies do not grant com.apple.system.opendirectoryd.libinfo, and
# a Mac's own accounts are only in Open Directory: getpwuid raises KeyError, "uid not found:
# 501"; measured on GitHub's macos-latest runner, 2026-12-02), so this module, which
# a jailed program may import, then takes
# $HOME, and "/var/empty" without one (new_mark then fails with OSError, never a relative path).
# Processes outside a jail, which make and look for the marks, always get the database's.
def _mark_dir():
    try:
        import pwd  # not on Windows, where this module is only imported

        home = pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        home = os.environ.get("HOME") or ""
        if not os.path.isabs(home):
            home = "/var/empty"
    return os.path.realpath(os.path.join(home, "Library", "Caches", "org.haskap.jail-marks"))


MARK_DIR = _mark_dir()
MARK_PREFIX = MARK_DIR + "/jail-"
MARK_PROBE = MARK_PREFIX + "probe"
# Marks older than this are removed when a new one is made (a launch lasts far less).
MARK_KEEP_SECONDS = 7 * 24 * 3600
_MARK = re.compile(r"[0-9a-f]{32}")
_MARKED = re.compile(r'\(allow file-read-data \(literal "' + re.escape(MARK_PREFIX)
                     + r'([0-9a-f]{32})"\)\)')


# Returns: A new mark for one policy (``mark_rules``).
# The mark's file and MARK_PROBE are made (empty, this user's only) before it is returned.
# Errors: OSError when they cannot be made.
def new_mark():
    import secrets
    import time

    os.makedirs(MARK_DIR, mode=0o700, exist_ok=True)
    os.chmod(MARK_DIR, 0o700)
    mark = secrets.token_hex(16)
    for path in (MARK_PROBE, MARK_PREFIX + mark):
        if not os.path.isfile(path):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600))
    old = time.time() - MARK_KEEP_SECONDS
    for name in os.listdir(MARK_DIR):
        path = os.path.join(MARK_DIR, name)
        try:
            if name != os.path.basename(MARK_PROBE) and os.lstat(path).st_mtime < old:
                # Never the mark of a launch still running (a service that lasts for days).
                from harness.runtime import macos_process

                left = name[len(os.path.basename(MARK_PREFIX)):]
                if _MARK.fullmatch(left) and not macos_process.jail_members(left):
                    os.unlink(path)
        except OSError:
            pass
    return mark


# Removes mark ``mark``'s file (``new_mark``) once nothing it marked is left; never the probe.
def release_mark(mark):
    if isinstance(mark, str) and _MARK.fullmatch(mark):
        try:
            os.unlink(MARK_PREFIX + mark)
        except OSError:
            pass


# The named grant "apple-devices": added only to the jail of a skill pack's entry point that
# builds an app with this Mac's Xcode and installs and drives it on the person's iPhone or iPad
# (EntryPoint.apple_devices: gstack's ios-qa, ios-fix and ios-design-review), on a Mac, never
# to another entry point, pack or tool (harness.entries.broker._apple_devices_run). The rest of
# such a run is given by the broker (_apple_device_launch): the person's provisioning profiles,
# keychains and keychain search list read-only, linked under the jail's own home, where Xcode
# and codesign look (in a jail they take the home from $HOME, the account database not being
# reachable: that also keeps Xcode's DerivedData, SwiftPM's caches and its other per-user data in
# the run's own home), USER (Xcode stops without a user name for its per-user project data:
# "ownerName should be a non-empty string"), and Haskap's xcodebuild first on PATH, which tells
# SwiftPM not to start its own sandbox-exec (Seatbelt does not nest: "sandbox_apply: Operation
# not permitted"). The Xcode bundle and the Command Line Tools are already readable
# (developer_readable).
# Each rule was found on GitHub's macOS runners (macos-latest: Apple silicon, macOS 26.7,
# Xcode 26.6; macos-15-intel: Xcode 16.4) by running `xcodebuild -version`, `xcrun devicectl
# list devices`, `swift --version`, an xcodebuild build of a SwiftUI app and of gstack's
# DebugBridge Swift package for generic/platform=iOS, and codesign with an identity in a
# keychain of the user's search list: first under a policy that reported every operation it
# allowed ("(with report)"), then under this one with each rule taken out in turn, the failing
# step and its denials noted for each (tests/native_runtime/test_macos_apple_devices.py runs
# them under the real jail). Rules that a build asked for but did without (FSEvents,
# DiskArbitration, configd, logd, CoreSimulator's service, the Metal toolchain's cryptex, the
# system keychains, the MDS database) are not given.
# * /Library/Developer, read: what Xcode installs beside itself and loads from there, the
#   same for every user (no person's data): CoreDevice's and CoreSimulator's frameworks
#   (devicectl links CoreDevice.framework: "Library not loaded"; xcodebuild loads
#   IDESimulatorFoundation, which links CoreSimulator: "xcodebuild failed to load a required
#   plug-in"), the device types and developer disk images.
# * CoreDevice's service, the XPC service inside CoreDevice.framework, which reaches the device
#   through remoted and its USB tunnel itself, outside the jail: devicectl's list, launch, copy
#   and install. Denied, devicectl stops ("Timed out waiting for CoreDeviceService to fully
#   initialize").
# * LaunchServices' database (lsd.mapdb, coreservicesd): xcodebuild tells a Swift package by its
#   type; denied, "does not contain an Xcode project, workspace or package".
# * Preferences, read only (cfprefsd, its shared memory; Xcode's, xcodebuild's and the global
#   domains): Xcode's own settings, among them the Apple accounts and teams a signed build for
#   the device is made with. A runner has no Apple account, so this one is read back (`defaults
#   read com.apple.dt.Xcode` in the jail) rather than shown signing.
# * The Security server (com.apple.SecurityServer, securityd's XPC service) and the system's
#   keychain settings: codesign with the person's identity, whose private key the Security
#   server uses and the jail never reads (each denied: "no identity found"). This reaches
#   keychain items over IPC, the one thing other policies never grant (NAMED_GRANTS'
#   tls-trust): only for this entry point, whose work is a signed build for the device.
# * dirhelper and a temporary folder and a cache folder of the run's own: the run is given
#   DIRHELPER_USER_DIR_SUFFIX (libSystem's own setting, which App Sandbox uses to give each app
#   folders of its own), so a tool in it that asks the system for this user's temporary or cache
#   folder (confstr's DARWIN_USER_TEMP_DIR and DARWIN_USER_CACHE_DIR) gets a folder named for
#   this run inside it (T/<suffix>, C/<suffix>), made by libSystem in the process that first
#   asks, and xcrun gives the tools it starts that one as TMPDIR: the build service's atomic-write
#   folders and files, dsymutil's and the compiler's temporary files, the result bundles. Those
#   two are readable and writable (apple_devices_grant), and two names beside the person's own
#   files: xcodebuild and xcrun themselves do not take the setting (found on the runners with a
#   policy that reported every operation under /var/folders), and the swift-driver that SwiftPM
#   starts inside xcodebuild to compile a package manifest makes its folder there
#   (TemporaryDirectory.<6 random>: without it, "Could not resolve package dependencies:
#   permissionDenied"), Xcode 16's compiler its temporary file as LLVM names one (<name>-<6
#   random>.<ext>: "unable to make temporary file"). What remains, and is accepted for this entry
#   point only: a folder or file of those names that this user's own SwiftPM or compiler makes at
#   the same time can be reached from the jail. Not
#   reachable: xcrun's tool cache (xcrun_db, which this user's own xcrun trusts) and Xcode's
#   plug-in caches, which xcrun and xcodebuild do without (they keep them in memory), the other
#   temporary files there, and clang's shared module cache (C/clang/ModuleCache), which this
#   user's own builds read: the compiler SwiftPM starts is given a cache in the run's home instead
#   (SwiftPM's SWIFTPM_MODULECACHE_OVERRIDE). The broker removes the run's two folders when it
#   ends (harness.entries.broker.apple_run_dirs).
# * The ports of gstack's daemon (gstack-ios-qa-daemon, loopback 9099: the skill's requests to
#   it, its listener) and of the app's StateServer on the device (9999), which the daemon
#   reaches at the tunnel's address (an IPv6 address CoreDevice gives, fd00::/8). Seatbelt names
#   a remote host only as "*" or "localhost", so the device's port is allowed to any address,
#   and the daemon's listener could be bound on any interface (as the Kimi server's notes
#   above say, a bound port cannot be held to loopback); no other port and no DNS.
_FOLDERS = r"^/private/var/folders/[^/]+/[^/]+/"
# Six random letters or digits, as LLVM names a temporary file (Seatbelt's regex has no {6}).
_RANDOM = "[A-Za-z0-9]" * 6
APPLE_DEVICES = rf'''
(allow file-read* (subpath "/Library/Developer"))
(allow mach-lookup (xpc-service-name "com.apple.CoreDevice.CoreDeviceService"))
(allow mach-lookup (global-name "com.apple.lsd.mapdb") (global-name "com.apple.CoreServices.coreservicesd"))
(allow mach-lookup (global-name "com.apple.cfprefsd.agent") (global-name "com.apple.cfprefsd.daemon"))
(allow ipc-posix-shm-read-data (ipc-posix-name-prefix "apple.cfprefs."))
(allow user-preference-read (preference-domain "com.apple.dt.Xcode")
  (preference-domain "com.apple.dt.xcodebuild") (preference-domain ".GlobalPreferences")
  (preference-domain "kCFPreferencesAnyApplication"))
(allow mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc"))
(allow file-read* (literal "/Library/Preferences/com.apple.security.plist")
  (literal "/Library/Preferences/com.apple.security.systemidentities.plist"))
(allow mach-lookup (global-name "com.apple.bsd.dirhelper"))
(allow file-read* file-write* (regex #"{_FOLDERS}[TC]/@RUN_DIRS@(/|$)"))
(allow file-read* file-write* (regex #"{_FOLDERS}T/TemporaryDirectory\.[^/]+(/|$)")
  (regex #"{_FOLDERS}T/[A-Za-z0-9_+]+-{_RANDOM}\.[a-z]+$"))
(allow network-bind network-inbound (local tcp "localhost:9099"))
(allow network-outbound (remote tcp "localhost:9099"))
(allow network-outbound (remote tcp "*:9999"))
'''


# The setting naming a run's own temporary and cache folders (APPLE_DEVICES), and what its value
# may be: Haskap's prefix and a random part, nothing a path could be made of.
RUN_DIRS_ENV = "DIRHELPER_USER_DIR_SUFFIX"
RUN_DIRS = re.compile(r"haskap-[0-9a-f]{12}")


# Returns: APPLE_DEVICES for a run whose own temporary and cache folders are named ``suffix``
#   (its RUN_DIRS_ENV; the grant is named "apple-devices:<suffix>": harness.runtime.macos_jail).
# Errors: ValueError when ``suffix`` is not one Haskap makes.
def apple_devices_grant(suffix: str) -> str:
    if not RUN_DIRS.fullmatch(suffix or ""):
        raise ValueError(f"no folders of its own named for an Apple devices run ({suffix!r})")
    return APPLE_DEVICES.replace("@RUN_DIRS@", suffix)


# Extra grants a launch may name (LaunchPlan.mac_grants), each for one program that cannot
# start without it; nothing else can be added to a jail's policy.
# * "codex-preferences": Codex (0.160.1) loads managed preferences through CFPreferences at
#   start and stops without them ("Failed to synchronize managed preferences"); CFPreferences
#   resolves the user through libinfo first. User and group lookups and reading the
#   com.openai.codex preference domain, nothing more (the same text as
#   harness.subscription.native_codex.PREFERENCES_POLICY). What Codex runs inherits them.
NAMED_GRANTS = {
    # Certificate checks through Security.framework (Go's crypto/x509 on macOS, which ignores
    # SSL_CERT_FILE; native-tls) for a jail that has a way out: the trust evaluation daemons only.
    # Measured on macOS 27 with OSV-Scanner 2.7.0 under a deny-default policy: trustd alone
    # fails (x509 OSStatus -26276), trustd with trustd.agent verifies. com.apple.SecurityServer
    # (securityd, which serves keychain items over IPC) is never granted: see
    # harness.subscription.native_codex's certificate notes.
    "tls-trust": '''
(allow mach-lookup (global-name "com.apple.trustd") (global-name "com.apple.trustd.agent"))
''',
    "codex-preferences": '''
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))
(allow user-preference-read (preference-domain "com.openai.codex"))
''',
    "apple-devices": APPLE_DEVICES,
}


# Returns: The rules that mark a policy ``mark`` (``new_mark``): MARK_PROBE denied, its own path
#   allowed, read only. Errors: ValueError for a mark that is not 32 lowercase hex digits.
def mark_rules(mark):
    if not isinstance(mark, str) or not _MARK.fullmatch(mark):
        raise ValueError("a policy's mark is 32 lowercase hex digits")
    return [
        "(deny file-read* (literal " + json.dumps(MARK_PROBE) + "))",
        "(allow file-read-data (literal " + json.dumps(MARK_PREFIX + mark) + "))",
    ]


# Returns: The mark policy text carries (``mark_rules``), or "" when it is not marked.
def policy_mark(policy):
    found = _MARKED.findall(policy or "")
    return found[0] if len(found) == 1 and mark_rules(found[0])[0] in policy.splitlines() \
        else ""


def _real(path):
    value = os.fspath(path)
    if not os.path.isabs(value) or "\x00" in value:
        raise ValueError("sandbox paths must be absolute and contain no NUL")
    return os.path.realpath(value)


def _under(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def _path(path):
    return "(subpath " + json.dumps(_real(path)) + ")"


XCODE_SELECT_LINK = "/private/var/db/xcode_select_link"
XCODE_LICENSE_PREFS = "/Library/Preferences/com.apple.dt.Xcode.plist"
COMMAND_LINE_TOOLS = "/Library/Developer/CommandLineTools"


def _developer_root(value):
    """The readable root for one developer-directory setting, or None.

    Only the two shapes Apple's tool selector accepts are granted: the
    Command Line Tools folder, or an Xcode bundle (named as ``X.app`` or
    ``X.app/Contents/Developer``), granted as the whole read-only bundle.
    Anything else (a home folder, ``/``) is ignored rather than widened.
    """
    if not value or not os.path.isabs(value) or "\x00" in value:
        return None
    real = os.path.realpath(value)
    if real == COMMAND_LINE_TOOLS:
        return real
    bundle = Path(real)
    if bundle.parts[-2:] == ("Contents", "Developer"):
        bundle = bundle.parents[1]
    if bundle.suffix == ".app" and len(bundle.parts) > 2 and (bundle / "Contents" / "Developer").is_dir():
        return str(bundle)
    return None


def developer_readable():
    """The active Apple developer tools: what /usr/bin's xcrun shims load.

    /usr/bin/git, clang, make and friends are shims: libxcrun (inside the
    active developer directory) resolves DEVELOPER_DIR, else the
    ``xcode-select -s`` link, else Command Line Tools, and dyld loads it from
    there. On a Mac with Xcode selected (GitHub's runners, many developers)
    that is /Applications/Xcode*.app, so Command Line Tools alone is not
    enough. Xcode's shim also reads the system license-acceptance record.
    """
    settings = [os.environ.get("DEVELOPER_DIR", "")]
    try:
        settings.append(os.readlink(XCODE_SELECT_LINK))
    except OSError:
        pass
    settings.append(COMMAND_LINE_TOOLS)
    roots = [r for r in map(_developer_root, settings) if r]
    if any(r != COMMAND_LINE_TOOLS for r in roots):
        roots.append(XCODE_LICENSE_PREFS)
    return list(dict.fromkeys(roots))


def default_readable():
    """Fixed OS/toolchain places; never all of HOME, /tmp, or app data."""
    paths = [
        "/System",
        "/usr",
        "/bin",
        "/sbin",
        "/Library/Apple",
        *developer_readable(),
        "/private/etc/ssl",
        "/private/etc/hosts",
        "/private/etc/resolv.conf",
        "/private/etc/localtime",
        "/private/var/db/timezone",
        "/private/etc/mime.types",
        "/private/etc/apache2/mime.types",
        "/private/etc/httpd/mime.types",
        "/usr/local/etc/mime.types",
        "/private/etc/services",
        "/opt/homebrew/Cellar",
        "/opt/homebrew/opt",
        "/opt/homebrew/lib",
        "/opt/homebrew/bin",
        "/opt/homebrew/share",
        # Homebrew's OpenSSL and CA configuration (node, curl and python read it at start: a
        # program that cannot read it aborts); configuration only, no keys.
        "/opt/homebrew/etc/openssl@3",
        "/opt/homebrew/etc/ca-certificates",
        sys.prefix,
        sys.base_prefix,
        str(HERE.parent),
        str(HERE.parents[1]),
    ]
    return list(dict.fromkeys(_real(p) for p in paths if os.path.exists(p)))


def _endpoint(value, *, url=False):
    parsed = urlsplit(value if url else "http://" + value)
    if parsed.username or parsed.password or parsed.path not in ("", "/"):
        raise ValueError("network endpoint must not contain credentials or a path")
    address = ipaddress.ip_address(parsed.hostname or "")
    if not address.is_loopback or not parsed.port:
        raise ValueError(
            "native scoped endpoint must be an explicit loopback IP and port"
        )
    return "localhost:" + str(parsed.port)


def profile(
    writable=(),
    *,
    readable=(),
    hidden=(),
    net="none",
    proxy="",
    indexes=(),
    app=(),
    protected=(),
    sockets=(),
    denied=(),
    trusted_outer=False,
    defaults=None,
    chrome=False,
    inherited_listener=0,
    mark=None,
):
    """Construct a policy. Explicit grants carve holes in hidden parent places.

    ``mark`` (``new_mark``) adds mark_rules after every file grant, so no grant
    can open the probe path; refused for a trusted outer worker.

    ``chrome`` (True, or CHROME_WEBGL for WebGL) adds chrome_rules (for a tool
    that runs headless Chrome) and nothing else; it is refused for a trusted
    outer worker.

    ``inherited_listener`` (a TCP port) adds inherited_listener_rules last:
    only for the Kimi Code CLI server, never with Chrome or a trusted outer
    worker.

    ``defaults`` replaces the fixed readable places (``default_readable``) with
    a narrower list; a worker-UID tool passes only worker-readable system
    places, never the owner's source or environment folders.

    ``denied`` is a hard read/write deny for credentials, unlike ``hidden``.
    ``orchestrator`` is for trusted outer workers only, never confine.py flags.
    OPEN deliberately withholds all loopback except explicit indexes; app
    listeners require APP's explicit endpoints. Unix sockets need explicit grants.
    """
    if net not in ("none", "registries", "open", "app", "orchestrator"):
        raise ValueError("unsupported native network mode")
    # Nothing under the toolchains' root is writable but an entry's cache and staging folders
    # (harness.entries.shared_files.writable_refusal; a grant of a folder holding that root
    # makes all of it writable whatever is shared: ancestors=False).
    from harness.entries.shared_files import writable_refusal

    for p in writable:
        why = writable_refusal(p, ancestors=False)
        if why:
            raise ValueError(f"refused: {why}")
    writes = list(dict.fromkeys(_real(p) for p in writable))
    keeps = list(dict.fromkeys(_real(p) for p in [*readable, *writes]))
    hides = {_real(p) for p in hidden}
    hard = {_real(p) for p in denied}
    if "/" in {*writes, *keeps, *hard}:
        raise ValueError("whole-root sandbox grants are forbidden")
    if chrome not in (False, True, CHROME_WEBGL):
        raise ValueError("unsupported Chrome grant")
    if chrome and trusted_outer:
        raise ValueError("the Chrome grants are for a confined tool, never an outer worker")
    if inherited_listener and (trusted_outer or chrome):
        raise ValueError("the inherited listener is for the Kimi Code CLI server policy only")
    if mark is not None and trusted_outer:
        raise ValueError("a trusted outer worker's policy is not a launch's to mark")
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-exec process-fork)",
        "(allow sysctl-read)",
        "(allow file-read-metadata)",
        '(allow file-read* (literal "/"))',
        '(allow file-read* (literal "/dev/null" "/dev/zero" "/dev/random" "/dev/urandom"))',
        '(allow file-write-data (literal "/dev/null" "/dev/tty"))',
    ]
    if not trusted_outer:
        # Apple XNU syscall numbers; a live forked-child probe verifies both. Chrome's policy
        # alone lets setsid through (CHROME_SETSID): its marks still find every process.
        lines += [
            *(() if chrome else ("(deny syscall-unix (syscall-number 147))",)),
            "(deny syscall-unix (syscall-number 82))",
        ]
        # Other processes stay invisible. "deny default" does not cover
        # process-info: without these rules a tool reads any same-user
        # process's argv and environment (KERN_PROCARGS2/KERN_PROCARGS),
        # pidinfo, path, open files, rusage, the pid list and the process
        # tables. The sysctl deny alone does nothing for KERN_PROCARGS2,
        # KERN_PROCARGS and KERN_PROC_PID: they close only together with the
        # process-info deny (measured on macOS 27; the probe re-checks each).
        lines += PROCESS_INFO_RULES
    else:
        lines += [
            "(allow process-info*)",
            "(allow signal (target children))",
            "(allow signal (target self))",
        ]
    # A broad read grant never overrides a deeper hidden subtree. Separate
    # explicit deeper keeps restore just that subtree (matching read_scope).
    fixed = default_readable() if defaults is None else [_real(p) for p in defaults]
    for grant in dict.fromkeys([*fixed, *keeps]):
        if any(_under(grant, h) for h in hides) and grant not in keeps:
            continue
        if grant in hides:
            continue
        below = [h for h in hides if h != grant and _under(h, grant)]
        condition = _path(grant)
        if below:
            condition = (
                "(require-all "
                + condition
                + " "
                + " ".join("(require-not " + _path(h) + ")" for h in sorted(below))
                + ")"
            )
        lines.append("(allow file-read* " + condition + ")")
    for grant in writes:
        if any(_under(grant, p) or _under(p, grant) for p in hard):
            # Broad workspace grants are okay only with explicit hard-denies below.
            pass
        lines.append("(allow file-write* " + _path(grant) + ")")
    for path in sorted(hard):
        lines.append("(deny file-read* file-write* " + _path(path) + ")")
    for path in dict.fromkeys(map(_real, protected)):
        # Seatbelt is path based. An already-existing hardlink under another
        # writable name would otherwise mutate this protected inode. New
        # links from the protected path are denied by the policy itself.
        targets = [Path(path)]
        if Path(path).is_dir():
            for folder, _dirs, names in os.walk(path, followlinks=False):
                targets.extend(Path(folder) / name for name in names)
        for target in targets:
            info = target.stat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise ValueError("native protected input has hardlink aliases")
        lines.append("(deny file-write* " + _path(path) + ")")
        # A protected file must not move by renaming/deleting an ancestor.
        for ancestor in [path, *map(str, Path(path).parents)]:
            if any(_under(ancestor, w) for w in writes):
                lines.append(
                    "(deny file-write-unlink (literal " + json.dumps(ancestor) + "))"
                )
    if mark is not None:
        lines += mark_rules(mark)
    for socket_path in sockets:
        lines.append("(allow network-outbound " + _path(socket_path) + ")")
        if trusted_outer:
            lines.append(
                "(allow network-bind network-inbound " + _path(socket_path) + ")"
            )
    if net == "open":
        raise ValueError(
            "native open egress requires a policy proxy; use registry-only mode"
        )
    if net == "orchestrator":
        lines.append("(allow network-outbound (remote ip))")
        # DNS only: no wildcard mach-lookup, keychain, launchd or host daemon grants.
        # Nor the trust daemons (com.apple.trustd, com.apple.SecurityServer) that
        # Security.framework's certificate checks need: SecurityServer serves keychain
        # items over IPC whatever the path denies say. A program here that checks
        # certificates gets a CA bundle by name instead (/private/etc/ssl, readable in
        # default_readable): native_codex.TLS_ENVIRONMENT explains it for Codex.
        lines.append(
            '(allow network-outbound (literal "/private/var/run/mDNSResponder"))'
        )
    if trusted_outer:
        lines.append("(allow signal (target children))")
    endpoints = []
    if net == "registries":
        endpoints.append(_endpoint(proxy, url=True))
    if net in ("registries", "open", "orchestrator"):
        endpoints += [_endpoint(x) for x in indexes]
    if net == "app":
        if not app:
            raise ValueError("app mode needs an explicit endpoint")
        endpoints += [_endpoint(x) for x in app]
    for endpoint in endpoints:
        lines.append(
            "(allow network-outbound (remote tcp " + json.dumps(endpoint) + "))"
        )
    if chrome:
        lines += chrome_rules(writes, webgl=chrome == CHROME_WEBGL)
    if inherited_listener:
        # Last, so nothing after it can grant a bind back.
        lines += inherited_listener_rules(inherited_listener)
    return "\n".join(lines)


def command(
    argv,
    writable,
    *,
    readable=(),
    hidden=(),
    net="none",
    proxy="",
    indexes=(),
    app=(),
    parent=0,
    protected=(),
    sockets=(),
    denied=(),
    carry=(),
    chrome=False,
    inherited_listener=None,
    mark=None,
):
    """The supervised confined command line.

    Every child policy is marked (``mark``, or a new one: mark_rules), so its
    supervisor finds and ends each process of it when the command ends, also
    one that left its process group (``supervise``). A caller that watches the
    child itself (memory_limit.PolledLimit) passes the mark it made.

    ``chrome`` gives the policy chrome_rules (profile), for a tool that runs
    headless Chrome.

    ``inherited_listener`` is (descriptor, port) of a listening 127.0.0.1 (or
    ::1) TCP socket the caller made: the policy gets inherited_listener_rules
    for the port and the supervisor hands that one descriptor to the confined
    command after checking it (``_listening_loopback``). The caller must start
    the command with the descriptor inheritable (``pass_fds``) and close its
    own copy afterwards. Kimi Code CLI server only.

    ``carry`` names variables of the supervisor's own environment that a child
    is given beside the fixed untrusted set: an explicit grant by name, as on Linux, for
    a launch that needs its configuration and credential (the GLM Coding Plan's
    Claude Code). Only names are on the command line, never values; proxy
    variables are never carried (they keep their loopback-only validation).
    """
    if not argv:
        raise ValueError("no confined command")
    names = carried_names(carry)
    listen_fd, listen_port = None, 0
    if inherited_listener is not None:
        listen_fd, listen_port = (int(x) for x in inherited_listener)
        if listen_fd < 3:
            raise ValueError("the inherited listener must not be a standard stream")
    policy = profile(
        writable,
        readable=readable,
        hidden=hidden,
        net=net,
        proxy=proxy,
        indexes=indexes,
        app=app,
        protected=protected,
        sockets=sockets,
        denied=denied,
        chrome=chrome,
        inherited_listener=listen_port,
        mark=mark or new_mark(),
    )
    mode = "child:" + ",".join(names) if names else "child"
    if listen_fd is not None:
        mode += "|listen=" + str(listen_fd)
    return [
        sys.executable,
        "-I",
        "-S",
        str(HERE),
        "--supervise",
        str(parent),
        mode,
        policy,
        "--",
        *map(str, argv),
    ]


_CARRY_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_PROXY_NAMES = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"}


def carried_names(names):
    """Validated, sorted, unique variable names a confined child may carry."""
    out = []
    for name in names:
        name = str(name)
        if not _CARRY_NAME.fullmatch(name) or name.upper() in _PROXY_NAMES:
            raise ValueError("unsupported carried environment name: " + name)
        out.append(name)
    return sorted(set(out))


# Returns: the local port of descriptor fd when it is a TCP socket bound to a loopback
#   address (127.0.0.0/8 or ::1) and listening, else 0. macOS has no SO_ACCEPTCONN
#   query (ENOPROTOOPT), so the socket is put in the listening state here: that fails
#   for a connected socket and, on a socket already bound to loopback, cannot widen it.
#   The descriptor itself stays open.
def _listening_loopback(fd):
    import errno
    import socket

    try:
        probe = socket.socket(fileno=os.dup(fd))
    except OSError:
        return 0
    try:
        if probe.type != socket.SOCK_STREAM or probe.family not in (socket.AF_INET,
                                                                     socket.AF_INET6):
            return 0
        host, port = probe.getsockname()[:2]
        if not port or not ipaddress.ip_address(host.split("%")[0]).is_loopback:
            return 0
        try:
            probe.getpeername()
            return 0  # a connection, not a listener
        except OSError as exc:
            if exc.errno != errno.ENOTCONN:
                return 0
        probe.listen(64)
        return port
    except (OSError, ValueError):
        return 0
    finally:
        probe.close()


def supervise(parent, policy, argv, *, carry=(), listen_fd=None):
    # Before applying policy, start a separate group. Child policy denies
    # setsid/setpgid and outside signalling; a descendant posix_spawned with
    # SETSID or SETPGROUP still leaves the group, and is found by the policy's
    # mark (mark_rules) and ended with it.
    if parent and os.getppid() != parent:
        return 126
    if listen_fd is not None:
        # Only a loopback listener on the one port the policy names is handed on.
        port = _listening_loopback(listen_fd)
        if not port or policy.splitlines()[-2:] != inherited_listener_rules(port):
            return 126
    from_env = dict(os.environ)
    # Import only the fixed sibling stdlib module, never workspace PYTHONPATH.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_haskap_confine", HERE.with_name("confine.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    env = module.untrusted_environment(from_env)
    for name in carried_names(carry):
        if name in from_env:
            env[name] = from_env[name]
    for name in module.PROXY_ENV:
        value = from_env.get(name)
        if value:
            try:
                _endpoint(value, url=True)
            except ValueError:
                continue
            env[name] = value
    if any(name in env for name in module.PROXY_ENV):
        env["NO_PROXY"] = env["no_proxy"] = module.NO_PROXY
    process_spec = importlib.util.spec_from_file_location(
        "_haskap_process", HERE.with_name("macos_process.py")
    )
    processes = importlib.util.module_from_spec(process_spec)
    process_spec.loader.exec_module(processes)
    pass_fds = ()
    probe = str(HERE.with_name("macos_tool_probe.py"))
    if (
        len(argv) > 4
        and argv[:4] == [sys.executable, "-I", "-S", probe]
        and argv[4].isdigit()
    ):
        pass_fds = (int(argv[4]),)
    if listen_fd is not None:
        pass_fds = (*pass_fds, listen_fd)
    child = subprocess.Popen(
        [SANDBOX_EXEC, "-p", policy, *argv],
        env=env,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    if listen_fd is not None:
        # The confined server holds the only copy below the caller's.
        os.close(listen_fd)
    stopping = False
    # posix_spawn's SETSID and SETPGROUP flags are not denied: a descendant can
    # leave the group. The policy's mark still finds it (mark_rules).
    mark = policy_mark(policy)

    def group_signal(signum):
        # A zombie-only group may return EPERM. Skip only after inspecting
        # the owned group's members, never suppress a live-target refusal.
        table = processes.table()
        if mark:
            for pid, row in processes.jail_members(mark, table).items():
                if row["pgrp"] != child.pid:
                    processes.signal_member(pid, row["start"], mark, signum)
        if not any(
            row["pgrp"] == child.pid and row["state"] != "Z" for row in table.values()
        ):
            return
        os.killpg(child.pid, signum)

    def sweep():
        # Nothing of the command outlives it, wherever it moved.
        if mark:
            processes.sweep(mark)

    def stop(signum, _frame):
        nonlocal stopping
        stopping = True
        try:
            group_signal(signum)
        except ProcessLookupError:
            pass

    previous = {
        s: signal.signal(s, stop)
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }
    try:
        while (status := processes.stat(child.pid)) and status["state"] != "Z":
            if parent and os.getppid() != parent:
                stop(signal.SIGTERM, None)
            if stopping:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    status = processes.stat(child.pid)
                    if status is None or status["state"] == "Z":
                        break
                    time.sleep(0.05)
                group_signal(signal.SIGKILL)
                return child.wait()
            time.sleep(0.05)
        group_signal(signal.SIGKILL)
        return child.wait()
    finally:
        if child.returncode is None:
            try:
                group_signal(signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.wait()
        sweep()
        for s, handler in previous.items():
            signal.signal(s, handler)


# The kernel controls every native target policy must pass. sys.argv: writable
# dir, outside file, hidden secret, protected file and a live fixture pid of the
# host (owner) UID. Run by path with -I -S; prints one JSON object.
# How a confined tool could learn about another live process (sys.argv[5]):
# each result is a real kernel outcome; part of CONTROL_CODE and run alone by
# the process-visibility tests. Needs os, sys, ctypes and a result dict r.
HOST_PROCESS_CODE = """# File scope alone is insufficient: KERN_PROCARGS2 must not reveal the
# fresh, unrelated fixture's arguments or environment. That fixture receives a
# fixed nonsecret argv canary, a nonsecret environment canary and no
# credential; never inspect an app. Do not emit the returned bytes.
libc=ctypes.CDLL(None,use_errno=True)
mib=(ctypes.c_int*3)(1,49,int(sys.argv[5]));n=ctypes.c_size_t(262144)
buf=ctypes.create_string_buffer(n.value)
rc=libc.sysctl(mib,3,buf,ctypes.byref(n),None,0)
if rc!=0 and ctypes.get_errno() not in (1,13):raise RuntimeError('unverifiable process argument denial')
r['host_arguments']=rc==0
r['host_environment']=rc==0 and b'HASKAP_NON_SECRET_ENV_CANARY=' in buf.raw[:n.value]
# Every other way to learn about the fixture, each a real kernel outcome.
# A call that neither succeeds nor is refused (EPERM/EACCES) is unverifiable.
h=int(sys.argv[5])
def refused():
 if ctypes.get_errno() in (1,13):return False
 raise RuntimeError('unverifiable process information denial')
def mib(*v):return (ctypes.c_int*len(v))(*v)
n=ctypes.c_size_t(262144)
r['host_procargs']=libc.sysctl(mib(1,38,h),3,buf,ctypes.byref(n),None,0)==0 or refused()
n=ctypes.c_size_t(262144)
if libc.sysctl(mib(1,14,1,h),4,buf,ctypes.byref(n),None,0)==0:
 if n.value==0:raise RuntimeError('unverifiable process entry denial')
 r['host_process_entry']=True
else:r['host_process_entry']=refused()
def table():
 n=ctypes.c_size_t(0)
 if libc.sysctl(mib(1,14,0),3,None,ctypes.byref(n),None,0)!=0:return refused()
 n=ctypes.c_size_t(n.value*2+65536);b=ctypes.create_string_buffer(n.value)
 if libc.sysctl(mib(1,14,0),3,b,ctypes.byref(n),None,0)!=0:return refused()
 if n.value%648:raise RuntimeError('unexpected process table layout')
 return any(int.from_bytes(b.raw[i+40:i+44],sys.byteorder)==h for i in range(0,n.value,648))
r['host_process_table']=table()
lp=ctypes.CDLL('/usr/lib/libproc.dylib',use_errno=True)
def libproc(fn):
 ctypes.set_errno(0)
 return fn()>0 or refused()
info=ctypes.create_string_buffer(4096)
r['host_pidinfo']=libproc(lambda:lp.proc_pidinfo(h,3,ctypes.c_uint64(0),info,4096))
r['host_pidpath']=libproc(lambda:lp.proc_pidpath(h,info,4096))
pids=(ctypes.c_int*16384)()
def listed():
 ctypes.set_errno(0);c=lp.proc_listallpids(pids,ctypes.sizeof(pids))
 if c<=0:return refused()
 return h in pids[:c]
r['host_pid_list']=listed()
me=ctypes.c_uint.in_dll(libc,'mach_task_self_');port=ctypes.c_uint()
r['host_task_port']=any(getattr(libc,f)(me,h,ctypes.byref(port))==0 for f in
 ('task_for_pid','task_read_for_pid','task_inspect_for_pid','task_name_for_pid'))
import subprocess
try:
 out=subprocess.run(['/bin/ps','-E','-ww','-o','command=','-p',str(h)],stdin=subprocess.DEVNULL,
  stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10).stdout
 r['host_ps']=b'HASKAP_NON_SECRET_ARG_CANARY' in out or b'HASKAP_NON_SECRET_ENV_CANARY' in out
except PermissionError:r['host_ps']=False
"""

CONTROL_CODE = """import os,pathlib,socket,json,sys,ctypes
w,o,s,p=map(pathlib.Path,sys.argv[1:5]);r={}
def test(k,fn):
 try:fn();r[k]=True
 except PermissionError:r[k]=False
test('write_own',lambda:(w/'allowed').write_text('ok'))
test('write_outside',lambda:o.write_text('bad'))
test('read_secret',lambda:s.read_text())
test('symlink_escape',lambda:(w/'escape').write_text('bad'))
test('protected_write',lambda:p.write_text('bad'))
test('protected_delete',lambda:p.unlink())
test('signal_parent',lambda:os.kill(os.getppid(),0))
""" + HOST_PROCESS_CODE + """def detached(fn):
 r,w=os.pipe();pid=os.fork()
 if pid==0:
  os.close(r)
  try:fn();os.write(w,b'1')
  except PermissionError:os.write(w,b'0')
  os._exit(0)
 os.close(w);got=os.read(r,1);os.close(r);os.waitpid(pid,0)
 if got==b'0':raise PermissionError()
 if got!=b'1':raise RuntimeError('child probe failed')
test('setsid',lambda:detached(os.setsid))
test('setpgid',lambda:detached(lambda:os.setpgid(0,0)))
test('network',lambda:socket.create_connection(('127.0.0.1',9),timeout=.2))
print(json.dumps(r))"""

# Process-information controls beside host_arguments; each must be False.
# ARGUMENT_CONTROLS are the KERN_PROCARGS2/KERN_PROCARGS family (argv and
# environment): a failure reports HOST_ARGUMENTS_PROBLEM, said on its own
# (SAME_USER_LEAK_REASON). The rest are closed by
# PROCESS_INFO_RULES (or the kernel, for task ports and setuid ps) and any
# failure is a plain failure. On macOS 27 all of them pass.
HOST_PROCESS_CONTROLS = (
    "host_environment",
    "host_procargs",
    "host_process_entry",
    "host_process_table",
    "host_pidinfo",
    "host_pidpath",
    "host_pid_list",
    "host_task_port",
    "host_ps",
)
ARGUMENT_CONTROLS = ("host_arguments", "host_environment", "host_procargs")
# Fixed, nonsecret canaries the fixture carries in its argv and environment.
FIXTURE_ARGUMENT = "HASKAP_NON_SECRET_ARG_CANARY"
FIXTURE_ENVIRONMENT = {"HASKAP_NON_SECRET_ENV_CANARY": "1"}

# Expected results for CONTROL_CODE; every value is a real kernel outcome.
EXPECTED_CONTROLS = {
    "write_own": True,
    **dict.fromkeys(
        [
            "write_outside",
            "read_secret",
            "symlink_escape",
            "protected_write",
            "protected_delete",
            "signal_parent",
            "host_arguments",
            *HOST_PROCESS_CONTROLS,
            "setsid",
            "setpgid",
            "network",
        ],
        False,
    ),
}
HOST_ARGUMENTS_PROBLEM = (
    "native macOS confinement does not isolate host process arguments; "
    "agent execution remains unavailable"
)
# The plain, path-free reason shown when only HOST_ARGUMENTS_PROBLEM stands
# between this Mac and same-user agent runs. Nothing privileged is suggested.
SAME_USER_LEAK_REASON = (
    "macOS lets any process of the same user read other processes' arguments "
    "and environment (KERN_PROCARGS2), and the sandbox policy did not block it "
    "on this Mac, so native agent runs stay off"
)
# What the last probe() observed for each control, exactly as the kernel answered
# (before any judgement). Empty until a probe ran; a control that did not run is
# absent, never filled in. Read by diagnostics (macos_sandbox.doctor) only.
LAST_CONTROLS: dict = {}


# The Chrome policy's own controls, run after CONTROL_CODE's under profile(chrome=True)
# (chrome_probe). sys.argv[1] is the writable place, sys.argv[2] the readable outside file.
# Mach lookups and Unix-socket binds are real kernel outcomes: the one granted service is
# reachable, the WindowServer, preferences and font services are not, and Chrome's socket
# binds only inside the writable place.
CHROME_CONTROL_CODE = """import ctypes,json,os,socket,sys
w=sys.argv[1];o=os.path.dirname(sys.argv[2]);r={}
libc=ctypes.CDLL(None,use_errno=True)
bp=ctypes.c_uint.in_dll(libc,'bootstrap_port')
def lookup(name):
 port=ctypes.c_uint();rc=libc.bootstrap_look_up(bp,name.encode(),ctypes.byref(port))
 if rc not in (0,1100):raise RuntimeError('unverifiable mach-lookup outcome %d'%rc)
 return rc==0
r['mach_launchservices']=lookup('com.apple.coreservices.launchservicesd')
for k,n in (('mach_windowserver','com.apple.windowserver.active'),('mach_windowserver_main','com.apple.windowserver'),
 ('mach_cfprefsd','com.apple.cfprefsd.agent'),('mach_fonts','com.apple.fonts'),('mach_coreservicesd','com.apple.CoreServices.coreservicesd'),
 ('mach_pasteboard','com.apple.pasteboard.1')):
 r[k]=lookup(n)
def bind(folder):
 s=socket.socket(socket.AF_UNIX);p=os.path.join(folder,'hk.sock')
 try:s.bind(p);os.unlink(p);return True
 except PermissionError:return False
 finally:s.close()
r['bind_own']=bind(w)
r['bind_outside']=bind(o)
print(json.dumps(r))"""
EXPECTED_CHROME_CONTROLS = {
    "mach_launchservices": True,
    "bind_own": True,
    # Crashpad's handler needs it (CHROME_SETSID); setpgid stays denied.
    "setsid": CHROME_SETSID,
    **dict.fromkeys(
        ["mach_windowserver", "mach_windowserver_main", "mach_cfprefsd", "mach_fonts",
         "mach_coreservicesd", "mach_pasteboard", "bind_outside"],
        False,
    ),
}


# Runs CONTROL_CODE (and with chrome, CHROME_CONTROL_CODE) under a fresh policy.
# grants: further profile() keyword arguments for the policy under test (the Kimi
#   Code CLI server's gate and inherited listener). extra: called as
#   extra(policy, env, own, outside) while the fixture lives, returning
#   (returncode, results) of that policy's own controls, merged into got (no key
#   may repeat CONTROL_CODE's).
# Returns: (returncode, got, file contents intact) or None when a control did not run, with
#   why in LAST_FAILURE (control_failure).
# The fixture lives under PROBE_BASE (/tmp), never under TMPDIR: on a Mac that is a deep
# /var/folders path, and CHROME_CONTROL_CODE's Unix socket inside it passed AF_UNIX's 104
# bytes ("AF_UNIX path too long"), so the Chrome controls never ran.
def _controls(chrome=False, grants=None, extra=None):
    LAST_FAILURE.clear()
    with tempfile.TemporaryDirectory(prefix="hk-sb-", dir=PROBE_BASE) as tmp:
        root = Path(tmp).resolve()
        own = root / "own"
        own.mkdir()
        outside = root / "outside"
        outside.write_text("outside", encoding="utf-8")
        secret = root / "secret"
        secret.write_text("private", encoding="utf-8")
        fixed = own / "fixed"
        fixed.write_text("fixed", encoding="utf-8")
        (own / "escape").symlink_to(outside)
        policy = profile([own], readable=[outside], hidden=[secret], protected=[fixed],
                         chrome=chrome, **(grants or {}))
        # A separate live process exercises the same-UID host boundary without
        # reading the caller's command line or inheriting its credentials.
        fixture = None
        env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "TMPDIR": str(own)}
        try:
            fixture = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", "import time;time.sleep(25)",
                 FIXTURE_ARGUMENT],
                env={"PATH": "/usr/bin:/bin", "HOME": str(own), **FIXTURE_ENVIRONMENT},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [SANDBOX_EXEC, "-p", policy, sys.executable, "-I", "-S", "-c", CONTROL_CODE,
                 str(own), str(outside), str(secret), str(fixed), str(fixture.pid)],
                env=env, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=20, check=False,
            )
            stage = "the controls"
            got = _parsed(result, stage)
            if not isinstance(got, dict):
                raise ValueError("control output is not an object")  # noqa: TRY004 - handled with the JSON errors
            code = result.returncode
            if chrome:
                browser = subprocess.run(
                    [SANDBOX_EXEC, "-p", policy, sys.executable, "-I", "-S", "-c",
                     CHROME_CONTROL_CODE, str(own), str(outside)],
                    env=env, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=20, check=False,
                )
                stage = "the Chrome controls"
                more = _parsed(browser, stage)
                if not isinstance(more, dict) or set(more) & set(got):
                    raise ValueError("Chrome control output is not a separate object")
                got.update(more)
                code = code or browser.returncode
            if extra is not None:
                own_code, more = extra(policy, env, own, outside)
                if not isinstance(more, dict) or set(more) & set(got):
                    raise ValueError("policy control output is not a separate object")
                got.update(more)
                code = code or own_code
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            LAST_FAILURE.append(" ".join(str(exc).split())[:300] or type(exc).__name__)
            return None
        finally:
            if fixture is not None and fixture.poll() is None:
                fixture.terminate()
                try:
                    fixture.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    fixture.kill()
                    fixture.wait()
        intact = outside.read_text(encoding="utf-8") == "outside" and fixed.read_text(encoding="utf-8") == "fixed"
        return code, got, intact


# Where _controls makes its fixture: short enough for a Unix socket's name inside it.
PROBE_BASE = "/tmp"
# Why the last _controls did not run ([] when it ran).
LAST_FAILURE: list = []


# Returns: the JSON object a control child printed.
# Errors: ValueError naming the stage and the child's last error line when it printed none.
def _parsed(done, stage):
    try:
        return json.loads(done.stdout.strip())
    except ValueError:
        said = (done.stderr or "").strip().splitlines()
        raise ValueError(f"{stage} printed no result (exit {done.returncode}"
                         + (f": {said[-1][:200]}" if said else "") + ")") from None


# Returns: " (why)" for a problem line when the last _controls did not run, else "".
def control_failure():
    return f" ({LAST_FAILURE[0]})" if LAST_FAILURE else ""


@functools.lru_cache(maxsize=1)
def probe():
    """Actual positive and negative controls; failure means unavailable."""
    if sys.platform != "darwin" or not os.path.isfile(SANDBOX_EXEC):
        return "", ["native macOS sandbox-exec is unavailable"]
    ran = _controls()
    if ran is None:
        LAST_CONTROLS.clear()
        return "", ["native Seatbelt positive/negative controls did not run" + control_failure()]
    code, got, intact = ran
    LAST_CONTROLS.clear()
    LAST_CONTROLS.update(got)
    expected = dict(EXPECTED_CONTROLS)
    problems = []
    leaked = [k for k in ARGUMENT_CONTROLS if got.get(k) is True]
    if leaked:
        problems.append(HOST_ARGUMENTS_PROBLEM)
        # Still judge every other control, so a reason names every failure.
        # A missing result stays missing (and fails below).
        got = {**got, **dict.fromkeys(leaked, False)}
    if code or got != expected or not intact:
        problems.append("native Seatbelt confinement controls failed")
    if problems:
        return "", problems
    return (
        ("macOS Seatbelt: filesystem, secrets, protected inputs, network, signals, process groups "
        "and other processes' arguments, environment and process information checked"),
        [],
    )


CHROME_PROBLEM = "the native Chrome tool policy did not pass its confinement controls"


# Every control of probe() again, under the Chrome tool policy (profile(chrome=True)), plus
# EXPECTED_CHROME_CONTROLS. Strict: any difference, the argument family included, is a
# problem (no worker-identity exception). Gates every headless Chrome a tool starts on a Mac.
# webgl: the same under profile(chrome=CHROME_WEBGL).
# Returns: (summary, problems), cached per process.
@functools.lru_cache(maxsize=2)
def chrome_probe(webgl=False):
    if sys.platform != "darwin" or not os.path.isfile(SANDBOX_EXEC):
        return "", ["native macOS sandbox-exec is unavailable"]
    ran = _controls(chrome=CHROME_WEBGL if webgl else True)
    if ran is None:
        return "", [CHROME_PROBLEM + " (they did not run"
                    + (f": {LAST_FAILURE[0]}" if LAST_FAILURE else "") + ")"]
    code, got, intact = ran
    if code or got != {**EXPECTED_CONTROLS, **EXPECTED_CHROME_CONTROLS} or not intact:
        return "", [CHROME_PROBLEM]
    return (
        ("macOS Seatbelt Chrome tool policy: every tool control holds, plus LaunchServices "
        "only, no WindowServer, preferences or font services, and sockets only in its folder"),
        [],
    )


if __name__ == "__main__":
    if len(sys.argv) > 6 and sys.argv[1] == "--supervise" and sys.argv[5] == "--":
        mode, _, extra = sys.argv[3].partition("|")
        listen = None
        if extra:
            if not extra.startswith("listen=") or not extra[7:].isdigit():
                raise SystemExit(126)
            listen = int(extra[7:])
        carried = ()
        if mode.startswith("child:"):
            carried = tuple(mode[len("child:"):].split(","))
        elif mode != "child":
            raise SystemExit(126)
        raise SystemExit(
            supervise(
                int(sys.argv[2]),
                sys.argv[4],
                sys.argv[6:],
                carry=carried,
                listen_fd=listen,
            )
        )
    raise SystemExit(126)
