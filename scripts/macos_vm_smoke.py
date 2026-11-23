#!/usr/bin/env python3
# scripts/macos_vm_smoke.py
# Purpose: A check, on a real Mac, of this Mac's Linux VM (harness.machines.local_vm) from
#   nothing to nothing, with one VM only: it is set up (the pinned runner and Debian image
#   downloaded and checked, first boot, Haskap's Linux side installed in it), measured idle,
#   used for one small catalog entry started through Haskap's broker in the guest (its
#   bubblewrap jail, with a way out forwarded home to a stand-in relay of this script's), then
#   stopped, and (with --remove) removed. It prints PASS or FAIL per check and these numbers:
#   the time of each setup phase, a later boot's time, and the runner process's CPU share and
#   resident memory on the Mac while the guest is idle and while the entry runs.
#   The entry's own program is not run (no model, no account): its own interpreter runs a short
#   probe, as scripts/macos_entry_smoke.py does natively. Nothing asks for a password.
# Usage: python3 scripts/macos_vm_smoke.py [entry-id] [--keep] [--remove] [--idle-seconds N]
#   --keep leaves the VM running at the end (it stops by itself when idle); --remove deletes
#   the VM afterwards (the next set-up downloads Debian again).
# Used by: a person on a Mac, once config/toolchains.yaml holds the VM's pins
#   (scripts/macos_vm_pin.py).

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# What the guest says of itself: the Linux controls the Mac lacks.
FACTS = ("import json, os, shutil, sys\n"
         "sys.path.insert(0, os.getcwd())\n"
         "from harness.runtime import confine_check\n"
         "out = {'kernel': os.uname().release, 'machine': os.uname().machine,\n"
         "       'bwrap': bool(shutil.which('bwrap')), 'xvfb': bool(shutil.which('Xvfb')),\n"
         "       'exec_check': bool(confine_check.notify_available())}\n"
         "print(json.dumps(out))\n")


# Returns: (CPU share in percent of one core, resident memory in MB) of process ``pid``,
#   averaged over ``seconds`` (one reading a second, from ps).
def measure(pid: int, seconds: int) -> tuple[float, float]:
    cpu, rss = [], []
    for _ in range(max(1, seconds)):
        p = subprocess.run(["/bin/ps", "-o", "%cpu=,rss=", "-p", str(pid)], capture_output=True,
                           text=True, check=False, env={"PATH": "/usr/bin:/bin"})
        parts = p.stdout.split()
        if len(parts) == 2:
            cpu.append(float(parts[0].replace(",", ".")))
            rss.append(int(parts[1]) / 1024)
        time.sleep(1)
    if not cpu:
        return 0.0, 0.0
    return round(sum(cpu) / len(cpu), 1), round(max(rss), 0)


def main() -> int:
    ap = argparse.ArgumentParser(description="set up, use, measure and stop the Mac's Linux VM")
    ap.add_argument("entry", nargs="?", default="mutmut",
                    help="a small entry the VM runs (default: mutmut, whose commands are "
                         "checked one by one on Linux)")
    ap.add_argument("--keep", action="store_true", help="leave the VM running at the end")
    ap.add_argument("--remove", action="store_true", help="remove the VM afterwards")
    ap.add_argument("--idle-seconds", type=int, default=30)
    args = ap.parse_args()
    if sys.platform != "darwin":
        print("FAIL: this check is for macOS")
        return 1
    sys.path.insert(0, str(ROOT))
    from harness.entries import broker, registry
    from harness.machines import local_vm, vm_session
    from scripts import macos_entry_smoke as base

    why = local_vm.unavailable()
    if why:
        print(f"FAIL: the Linux VM cannot be set up here: {why}")
        return 1
    entry = registry.get(args.entry)
    if entry is None:
        print(f"FAIL: no catalog entry named {args.entry!r}")
        return 1
    conf = local_vm.settings()
    print(f"VM: {conf['memory_mb']} MB, {conf['cpus']} cores (this Mac: "
          f"{local_vm.limits()['host']})")
    good, times, last = True, {}, {"phase": "", "at": time.monotonic()}

    def phase(name: str, done: int = 0, total: int = 0) -> None:
        if name != last["phase"]:
            now = time.monotonic()
            if last["phase"]:
                times[last["phase"]] = round(now - last["at"], 1)
            last.update(phase=name, at=now)
            print(f"  … {local_vm.PHASES.get(name, name)}", flush=True)

    tmp = Path(tempfile.mkdtemp(prefix="hx-vmsmoke-", dir="/tmp")).resolve()
    stop_way_out = None
    try:
        began = time.monotonic()
        local_vm.set_up(phase)
        phase("done")
        print("setup phases (seconds): " + json.dumps(times)
              + f"; in all {round(time.monotonic() - began, 1)}")
        good &= base._report("the VM is set up", local_vm.state().get("ready") is True)
        # A later boot, timed: stopped, then started as a run would start it.
        local_vm.stop()
        boot = local_vm.start()
        print(f"boot time (a later start, until it answers over SSH): {boot['boot_s']} s")
        pid = local_vm.pid()
        good &= base._report("the VM's runner is running", bool(pid))
        facts = local_vm.run(local_vm.guest_env() + local_vm.guest_python() + " -c "
                             + __import__("shlex").quote(FACTS), timeout=120)
        said = json.loads((facts.stdout or "{}").strip().splitlines()[-1] or "{}")
        print("guest: " + json.dumps(said))
        good &= base._report("the guest is Linux at the Mac's own architecture",
                             said.get("machine") in ("aarch64", "x86_64"))
        good &= base._report("bubblewrap, Xvfb and the exec check are there",
                             bool(said.get("bwrap") and said.get("xvfb")
                                  and said.get("exec_check")), json.dumps(said))
        print(f"measuring the idle VM for {args.idle_seconds} s …", flush=True)
        time.sleep(10)
        idle = measure(pid, args.idle_seconds)
        print(f"idle: {idle[0]} % CPU, {idle[1]:.0f} MB resident (vfkit, pid {pid})")

        # One entry through Haskap's broker in the guest, its way out forwarded home.
        work, outputs, private = tmp / "work", tmp / "out", tmp / "tmp"
        for d in (work, outputs, private, tmp / "risk"):
            d.mkdir()
        (work / "probe.py").write_text(base.PROBE, encoding="utf-8")
        stop_way_out = base._way_out(private / "relay.sock")
        running: list = []
        with vm_session.open_session() as vm:
            t0 = time.monotonic()
            installed = vm.installed(entry, lambda e: print("  … " + e["reason"], flush=True))
            print(f"entry installed in the VM: {round(time.monotonic() - t0, 1)} s")
            vm.places = [work, outputs]
            vm.push(vm.places)
            python = installed / "venv" / "bin" / "python"
            # Its python links to the interpreter it was made from, which the jail reads
            # too, as an adapter's plan names it (install.interpreter_root, in the guest).
            cfg = local_vm.run("sed -n 's/^home *= *//p' "
                               + __import__("shlex").quote(str(installed / "venv/pyvenv.cfg")))
            home = (cfg.stdout or "").strip().splitlines()
            interpreter = [str(Path(home[0]).parent)] if cfg.returncode == 0 and home else []
            plan = {"argv": [str(python), "-I", str(work / "probe.py"),
                             # In hex, as base.PROBE reads them.
                             "/home/haskap".encode().hex(),
                             # A guest folder with something in it that the jail is given
                             # nothing under: its login keys' folder.
                             "/home/haskap/.ssh".encode().hex()],
                    "env": {"HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}",
                            "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                    "chdir": str(work), "ro": [str(installed), *interpreter],
                    "rw": [str(work), str(outputs)]}
            request = {"op": "launch", "entry": entry.id, "proxy_socket": "/tmp/relay.sock",
                       "plan": plan, "exec_record": str(outputs / "execs.jsonl")}
            # Its safety check, as a real run gives one: an entry whose commands are
            # checked at exec (risky_commands: execve-audit) is refused without it.
            from harness.entries import risk_service
            from harness.runtime import risk_checker

            risk = risk_service.serve(risk_checker.RiskChecker(tmp / "risk"),
                                      agent=entry.id, parent=private)
            risk_sock = risk.__enter__()
            request["risk_socket"] = "/tmp/" + str(risk_sock.relative_to(private))
            sock = vm.broker(request, private)
            sampler = threading.Thread(target=lambda: running.append(measure(pid, 8)))
            sampler.start()
            t0 = time.monotonic()
            first, ended = base._launch(Path(sock), request)
            took = round(time.monotonic() - t0, 1)
            sampler.join()
            lost = vm.finish()
            risk.__exit__(None, None, None)
        if first.get("event") != "started":
            good &= base._report("the entry started in the VM's sandbox", False,
                                 str(first.get("reason") or "the broker said nothing"))
        else:
            lines = [ln for ln in str(ended.get("output") or "").splitlines()
                     if ln.startswith("{")]
            probe = json.loads(lines[-1]) if lines else {}
            print(f"entry run: {took} s; probe: " + json.dumps(probe))
            good &= base._report("the entry started in the VM's sandbox", bool(probe),
                                 str(ended.get("output"))[-400:])
            good &= base._report("the guest's own files are not readable from the jail",
                                 str(probe.get("documents")).startswith("refused:"),
                                 str(probe.get("documents")))
            good &= base._report("no internet in the jail",
                                 str(probe.get("internet")).startswith("refused:"),
                                 str(probe.get("internet")))
            good &= base._report("no name lookups in the jail",
                                 str(probe.get("dns")).startswith("refused:"),
                                 str(probe.get("dns"))[:200])
            # The broker gives no way out at all to an entry that calls no model and reaches
            # no host of its own, whatever socket the run names.
            offline = (entry.manifest.models.protocol == "none"
                       and not broker._hosts(entry.manifest) and not broker._web(entry.manifest))
            if offline:
                good &= base._report("an entry with no network gets no way out",
                                     str(probe.get("way_out")).startswith("refused:"),
                                     str(probe.get("way_out")))
            else:
                good &= base._report("its way out reaches the Mac's relay",
                                     "200" in str(probe.get("way_out")),
                                     str(probe.get("way_out")))
            good &= base._report("what it wrote came back", not lost, lost)
            execs = outputs / "execs.jsonl"
            seen = execs.read_text(encoding="utf-8").count("\n") if execs.is_file() else 0
            print(f"exec check: {seen} exec(s) recorded")
            good &= base._report("the exec check saw its commands", seen > 0,
                                 f"{seen} exec(s) recorded")
        if running:
            print(f"running: {running[0][0]} % CPU, {running[0][1]:.0f} MB resident")
    except Exception as exc:  # noqa: BLE001 - the check reports any failure and cleans up
        good = base._report("the check ran to its end", False, f"{type(exc).__name__}: {exc}")
    finally:
        if stop_way_out is not None:
            stop_way_out()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
        if not args.keep:
            t0 = time.monotonic()
            local_vm.stop()
            print(f"stopped in {round(time.monotonic() - t0, 1)} s")
            good &= base._report("the VM's runner is gone", not local_vm.pid())
        if args.remove:
            print(local_vm.remove())
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
