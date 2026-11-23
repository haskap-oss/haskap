# harness/runtime/no_core.py
# Purpose: Keeps a process Haskap starts from ever writing a core dump. A core dump holds
#   the process's memory, and so could hold a plan's token or a run's secrets; the limit is
#   set to 0 both soft and hard, so neither the process nor anything it starts (a jail's
#   whole tree inherits it through bubblewrap and systemd-run) can raise it again.
# Used by: harness.entries.broker (every jail it starts), harness.entries.remote (the
#   connection to a machine), harness.runtime.browser_relay (the browser's jail),
#   harness.runtime.display (the X server's jail), tests/entries. The standard-library-only
#   programs (harness.entries.remote_agent, harness.subscription.claude_forward,
#   harness.runtime.netjail_forward) set the same limit on themselves.

import sys

if sys.platform != "win32":
    import resource


# Sets this process's core dump size limit to 0, soft and hard. Given to subprocess.Popen as
# ``preexec_fn``, it runs in the child before the program starts. That is safe in a process
# with threads (ruff's PLW1509 warns of the general case): it is one system call, with no
# import, no lock and no Python object of another thread.
# Errors: OSError or ValueError from setrlimit (lowering a limit does not fail on Linux);
#   as a preexec_fn, the launch then fails and nothing starts.
def off() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
