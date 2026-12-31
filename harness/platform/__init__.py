# harness/platform/__init__.py
# Purpose: Haskap's code for each system it runs on, one folder each: linux/ (a jail's network
#   and its relay, and the exec check's Rust supervisor, command-check), macos/ (the Seatbelt
#   sandbox and the Mac's jails, processes and sockets), windows/ (the AppContainer sandbox and
#   the Windows launcher, forwarder and jails), and shared/ (native code more than one system
#   uses: the sandbox helpers, haskap-helper, and native, the part of Haskap's backend that is
#   Rust, which native.py loads and native_build.py builds), with bin/ where a build stages them. harness/runtime keeps what every system shares and chooses among these.
# Used by: harness.runtime (jail, confine, broker's launches) and the modules that import a
#   system's own code, as harness.platform.<system>.<module>.
