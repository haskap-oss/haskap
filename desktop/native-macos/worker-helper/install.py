# desktop/native-macos/worker-helper/install.py
# Purpose: Install or remove the native worker identity boundary (worker accounts, root-owned
#   helper files, on-demand LaunchDaemons). The only part of the helper that needs root.
# Used by: install.sh / uninstall.sh beside it (run by the person with sudo); tests run
#   --dry-run and build plans with injected system state. Loads harness/runtime/macos_worker.py
#   by path for the shared slot model and launchd/config rendering.

"""Install or remove the Haskap native worker identity helper.

    sudo desktop/native-macos/worker-helper/install.sh             # install / update
    desktop/native-macos/worker-helper/install.sh --dry-run        # show the plan, change nothing
    sudo desktop/native-macos/worker-helper/uninstall.sh           # remove (keeps nothing running)

What install creates (all recorded in a root-owned journal):
- worker groups and hidden non-login users _haskapw1.._haskapwN (UIDs/GIDs from
  460-499, shell /usr/bin/false, home /var/empty, no password, no admin group);
- /Library/Application Support/Haskap/WorkerHelper (root-owned launcher, tool
  probe, config, journal, socket directory);
- /Library/Application Support/Haskap/Workers/slotN (root:_haskapwN 1770, with
  inheritable ACL entries for the owner and that slot only);
- /Library/LaunchDaemons/com.haskap.worker.slotN.plist, bootstrapped into the
  system domain. Jobs start only when the owner connects (no RunAtLoad/KeepAlive).

It never repurposes an existing account, group, file or job it did not create,
never touches the Linux VM, the person's repositories, sign-ins or app data, and
starts no worker. Re-running is idempotent. Uninstall reverses exactly the
journal; worker run data is removed only with --remove-worker-data.

Standard library only, Python 3.9 compatible (the system /usr/bin/python3).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DSCL = "/usr/bin/dscl"
LAUNCHCTL = "/bin/launchctl"
CHMOD = "/bin/chmod"
PKILL = "/usr/bin/pkill"
DSCACHEUTIL = "/usr/bin/dscacheutil"
DEFAULT_PYTHON = "/Library/Developer/CommandLineTools/usr/bin/python3"
OWNER_ACL = ("list,add_file,search,delete,add_subdirectory,delete_child,readattr,writeattr,"
             "readextattr,writeextattr,readsecurity,file_inherit,directory_inherit")
SLOT_ACL = OWNER_ACL + ",only_inherit"


def load_model():
    spec = importlib.util.spec_from_file_location(
        "_haskap_macos_worker", REPO / "harness" / "runtime" / "macos_worker.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


model = load_model()


class InstallError(Exception):
    pass


# ---------------------------------------------------------------- system state


@dataclass
class SystemState:
    users: dict = field(default_factory=dict)       # name -> uid
    groups: dict = field(default_factory=dict)      # name -> gid
    loaded: set = field(default_factory=set)        # launchd labels in the system domain
    files: dict = field(default_factory=dict)       # path -> bytes, for files that exist
    dirs: dict = field(default_factory=dict)        # existing directory -> (uid, mode)


def _dscl_list(kind, key):
    try:
        out = subprocess.run([DSCL, ".", "-list", kind, key], capture_output=True, text=True,
                             check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        raise InstallError("could not read local accounts with dscl")
    result = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("-").isdigit():
            result[parts[0]] = int(parts[-1])
    return result


def read_state(layout, labels) -> SystemState:
    state = SystemState(users=_dscl_list("/Users", "UniqueID"),
                        groups=_dscl_list("/Groups", "PrimaryGroupID"))
    for label in labels:
        try:
            done = subprocess.run([LAUNCHCTL, "print", "system/" + label], capture_output=True,
                                  timeout=30, check=False)
            if done.returncode == 0:
                state.loaded.add(label)
        except (OSError, subprocess.SubprocessError):
            pass
    for path in [layout.config, layout.launcher, layout.tool_probe, layout.journal,
                 *[layout.daemons / (model.LABEL_PREFIX + str(i) + ".plist")
                   for i in range(1, model.MAX_SLOTS + 1)]]:
        if path.is_file():
            state.files[str(path)] = path.read_bytes()
    for path in [layout.base, layout.helper, layout.sockets, layout.workers,
                 *[layout.workers / ("slot%d" % i) for i in range(1, model.MAX_SLOTS + 1)]]:
        if path.is_dir():
            info = os.lstat(path)
            state.dirs[str(path)] = (info.st_uid, info.st_mode & 0o7777)
    return state


def read_journal(layout):
    try:
        info = os.lstat(layout.journal)
    except FileNotFoundError:
        return None
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise InstallError("the worker helper journal is not root-owned; refusing to use it")
    journal = json.loads(layout.journal.read_text())
    if journal.get("protocol") != model.PROTOCOL:
        raise InstallError("the worker helper journal has an unknown protocol")
    return journal


# ---------------------------------------------------------------- plans


@dataclass
class Step:
    text: str
    argv: list = None          # a command to run
    write: tuple = None        # (path, bytes, mode, uid, gid)
    mkdir: tuple = None        # (path, mode, uid, gid)
    remove: str = None         # a file to remove
    rmdir: str = None          # an empty directory to remove
    rmtree: str = None         # worker data, only with --remove-worker-data
    record: dict = None        # journal additions after this step succeeds
    allow_fail: bool = False

    def describe(self):
        if self.argv:
            return "%s\n    $ %s" % (self.text, " ".join(shlex.quote(a) for a in self.argv))
        return self.text


def _dir_step(path, mode, uid, gid, state, ours, *, shared=False):
    """Create (or re-assert) a directory we own; never take over someone else's.

    shared: an existing root-owned, non-writable parent we only pass through.
    """
    key = str(path)
    if key in state.dirs and key not in ours:
        owner, current = state.dirs[key]
        if shared and owner == 0 and not current & 0o022:
            return None
        raise InstallError("%s exists and was not created by this installer" % key)
    return Step("directory %s (%o, %d:%d)" % (path, mode, uid, gid),
                mkdir=(key, mode, uid, gid), record={"dirs": [key]})


def install_plan(layout, state, *, owner_name, owner_uid, owner_gid, slots_count, python,
                 journal=None, launcher_bytes=None, tool_probe_bytes=None):
    """Ordered steps that converge the system on the installed boundary."""
    if owner_uid == 0:
        raise InstallError("the owner must be the person's own account, not root")
    previous = [model.Slot(int(s["index"]), int(s["uid"]), int(s["gid"]))
                for s in (journal or {}).get("slots", [])]
    if journal and journal.get("owner_uid") != owner_uid:
        raise InstallError("the helper is installed for a different owner; uninstall it first")
    for slot in previous:
        if state.users.get(slot.name) not in (None, slot.uid) or \
                state.groups.get(slot.name) not in (None, slot.gid):
            raise InstallError("journaled worker account %s was changed outside the installer"
                               % slot.name)
    slots = model.allocate(slots_count, used_uids=state.users.values(),
                           used_gids=state.groups.values(), existing_users=state.users,
                           existing_groups=state.groups, previous=previous)
    if len(previous) > slots_count:
        raise InstallError("reducing the worker slot count needs an uninstall first")
    # Refuse files/jobs we would overwrite but did not create.
    ours = set((journal or {}).get("files", []))
    for slot in slots:
        plist = str(slot.plist(layout))
        if plist in state.files and plist not in ours:
            raise InstallError("%s exists and was not created by this installer" % plist)
        if slot.label in state.loaded and plist not in ours:
            raise InstallError("launchd job %s exists and is not ours" % slot.label)
    for path in (layout.config, layout.launcher, layout.tool_probe):
        if str(path) in state.files and str(path) not in ours:
            raise InstallError("%s exists and was not created by this installer" % path)

    launcher_bytes = launcher_bytes if launcher_bytes is not None else model.LAUNCHER_SOURCE.read_bytes()
    tool_probe_bytes = (tool_probe_bytes if tool_probe_bytes is not None
                        else model.TOOL_PROBE_SOURCE.read_bytes())
    import hashlib
    config = model.render_config(slots, layout, owner_uid=owner_uid, owner_gid=owner_gid,
                                 python=python,
                                 launcher_sha=hashlib.sha256(launcher_bytes).hexdigest(),
                                 tool_probe_sha=hashlib.sha256(tool_probe_bytes).hexdigest())
    plists = {slot.index: model.render_plist(slot, layout, owner_uid=owner_uid,
                                             owner_gid=owner_gid, python=python)
              for slot in slots}
    files = [(layout.launcher, launcher_bytes), (layout.tool_probe, tool_probe_bytes),
             (layout.config, config)] + [(s.plist(layout), plists[s.index]) for s in slots]
    changed = any(state.files.get(str(path)) != data for path, data in files)

    steps = [Step("record the owner and protocol in the journal",
                  record={"protocol": model.PROTOCOL, "owner_uid": owner_uid,
                          "owner_name": owner_name})]
    ours_dirs = set((journal or {}).get("dirs", []))
    # The helper directory (and so the journal) exists before any account is
    # created, so every later creation is journaled as soon as it succeeds.
    for path in (layout.base, layout.helper, layout.sockets, layout.workers):
        step = _dir_step(path, 0o755, 0, 0, state, ours_dirs, shared=path == layout.base)
        if step is not None:
            steps.append(step)
    for slot in slots:
        if slot.name not in state.groups:
            for argv in (["-create", "/Groups/" + slot.name],
                         ["-create", "/Groups/" + slot.name, "PrimaryGroupID", str(slot.gid)],
                         ["-create", "/Groups/" + slot.name, "RealName", "Haskap worker %d" % slot.index],
                         ["-create", "/Groups/" + slot.name, "Password", "*"]):
                steps.append(Step("worker group %s (gid %d)" % (slot.name, slot.gid),
                                  argv=[DSCL, "."] + argv,
                                  record={"groups": [slot.name]}))
        if slot.name not in state.users:
            for argv in (["-create", "/Users/" + slot.name],
                         ["-create", "/Users/" + slot.name, "UniqueID", str(slot.uid)],
                         ["-create", "/Users/" + slot.name, "PrimaryGroupID", str(slot.gid)],
                         ["-create", "/Users/" + slot.name, "UserShell", "/usr/bin/false"],
                         ["-create", "/Users/" + slot.name, "NFSHomeDirectory", "/var/empty"],
                         ["-create", "/Users/" + slot.name, "RealName", "Haskap worker %d" % slot.index],
                         ["-create", "/Users/" + slot.name, "Password", "*"],
                         ["-create", "/Users/" + slot.name, "IsHidden", "1"]):
                steps.append(Step("worker user %s (uid %d, non-login)" % (slot.name, slot.uid),
                                  argv=[DSCL, "."] + argv,
                                  record={"users": [slot.name]}))
        steps.append(Step("journal worker slot %d" % slot.index,
                          record={"slots": [{"index": slot.index, "uid": slot.uid,
                                             "gid": slot.gid, "name": slot.name}]}))
    if any(s.name not in state.users or s.name not in state.groups for s in slots):
        steps.append(Step("refresh the directory cache", argv=[DSCACHEUTIL, "-flushcache"],
                          allow_fail=True))
    for slot in slots:
        root = slot.root(layout)
        steps.append(_dir_step(root, model.SLOT_MODE, 0, slot.gid, state, ours_dirs))
        steps.append(Step("reset ACL of %s" % root, argv=[CHMOD, "-N", str(root)]))
        steps.append(Step("owner access to %s run roots" % slot.name,
                          argv=[CHMOD, "+a", "user:%s allow %s" % (owner_name, OWNER_ACL), str(root)]))
        steps.append(Step("%s access to its own run roots only" % slot.name,
                          argv=[CHMOD, "+a", "user:%s allow %s" % (slot.name, SLOT_ACL), str(root)]))
    if changed:
        for label in sorted(state.loaded & {s.label for s in slots}):
            steps.append(Step("stop %s before replacing its files" % label,
                              argv=[LAUNCHCTL, "bootout", "system/" + label], allow_fail=True))
        for path, data in files:
            steps.append(Step("install %s" % path, write=(str(path), data, 0o644, 0, 0),
                              record={"files": [str(path)]}))
    for slot in slots:
        if changed or slot.label not in state.loaded:
            steps.append(Step("register on-demand job %s (starts only on connection)" % slot.label,
                              argv=[LAUNCHCTL, "bootstrap", "system", str(slot.plist(layout))],
                              record={"labels": [slot.label]}))
    return steps


def uninstall_plan(layout, state, journal, *, remove_data=False, nonempty=()):
    if not journal:
        raise InstallError("no worker helper journal; nothing installed by this installer")
    nonempty = set(nonempty)
    steps = []
    slots = [model.Slot(int(s["index"]), int(s["uid"]), int(s["gid"])) for s in journal.get("slots", [])]
    blocked = [str(s.root(layout)) for s in slots if str(s.root(layout)) in nonempty]
    if blocked and not remove_data:
        raise InstallError("worker run data remains in %s; re-run with --remove-worker-data "
                           "to delete it" % ", ".join(blocked))
    for label in journal.get("labels", []):
        steps.append(Step("unregister %s" % label, argv=[LAUNCHCTL, "bootout", "system/" + label],
                          allow_fail=True))
    for slot in slots:
        if state.users.get(slot.name) == slot.uid:
            steps.append(Step("end every remaining %s process" % slot.name,
                              argv=[PKILL, "-KILL", "-U", str(slot.uid)], allow_fail=True))
    for path in journal.get("files", []):
        steps.append(Step("remove %s" % path, remove=path))
    for slot in slots:
        root = str(slot.root(layout))
        if root in nonempty:
            steps.append(Step("delete worker run data in %s" % root, rmtree=root))
    # Only accounts this installer created, and only while their IDs still
    # match the journal (a partially journaled slot is matched by name alone).
    known = {s.name: s for s in slots}
    for kind, created, current, ident in (
            ("user", journal.get("users", []), state.users, lambda s: s.uid),
            ("group", journal.get("groups", []), state.groups, lambda s: s.gid)):
        for name in created:
            if not name.startswith(model.ACCOUNT_PREFIX) or name not in current:
                continue
            if name in known and current[name] != ident(known[name]):
                raise InstallError("worker %s %s changed outside the installer" % (kind, name))
            steps.append(Step("delete worker %s %s" % (kind, name),
                              argv=[DSCL, ".", "-delete",
                                    ("/Users/" if kind == "user" else "/Groups/") + name]))
    steps.append(Step("remove the socket directory contents", rmtree=str(layout.sockets)
                      if str(layout.sockets) in journal.get("dirs", []) else None))
    steps.append(Step("remove the journal", remove=str(layout.journal)))
    for path in sorted(journal.get("dirs", []), key=lambda p: -len(p)):
        steps.append(Step("remove directory %s if empty" % path, rmdir=path))
    return [s for s in steps if s.argv or s.write or s.mkdir or s.remove or s.rmdir or s.rmtree
            or s.record]


# ---------------------------------------------------------------- execution


def _merge(journal, record):
    for key, value in record.items():
        if isinstance(value, list):
            existing = journal.setdefault(key, [])
            for item in value:
                if item not in existing:
                    existing.append(item)
        else:
            journal[key] = value


def _atomic_write(path, data, mode, uid, gid):
    path = Path(path)
    fd, temp = tempfile.mkstemp(prefix=".install-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chown(temp, uid, gid)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def apply(steps, layout, *, journal, write_journal=True, out=sys.stdout):
    """Run steps as root; journal each creation as soon as it succeeds."""
    journal = dict(journal or {})

    def save():
        if write_journal and layout.helper.is_dir():
            _atomic_write(layout.journal, (json.dumps(journal, indent=2, sort_keys=True) + "\n").encode(),
                          0o644, 0, 0)

    for step in steps:
        print("- " + step.text, file=out)
        if step.argv:
            done = subprocess.run(step.argv, capture_output=True, text=True, check=False)
            if done.returncode and not step.allow_fail:
                save()
                raise InstallError("step failed (%s): %s" % (step.text, done.stderr.strip()[:300]))
        if step.mkdir:
            path, mode, uid, gid = step.mkdir
            if os.path.islink(path):
                raise InstallError("refusing a symlink at " + path)
            os.makedirs(path, exist_ok=True)
            os.chown(path, uid, gid)
            os.chmod(path, mode)
        if step.write:
            _atomic_write(*step.write)
        if step.remove and os.path.lexists(step.remove):
            os.unlink(step.remove)
        if step.rmtree and os.path.isdir(step.rmtree) and not os.path.islink(step.rmtree):
            for child in Path(step.rmtree).iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        if step.rmdir and os.path.isdir(step.rmdir):
            try:
                os.rmdir(step.rmdir)
            except OSError:
                print("  kept non-empty %s" % step.rmdir, file=out)
        if step.record:
            _merge(journal, step.record)
            if step.remove != str(layout.journal):
                save()
    return journal


def print_plan(steps, out=sys.stdout):
    if not steps:
        print("Nothing to do.", file=out)
    for step in steps:
        print("- " + step.describe(), file=out)


# ---------------------------------------------------------------- command line


def _owner(args):
    import pwd

    if args.owner:
        entry = pwd.getpwnam(args.owner)
    elif os.environ.get("SUDO_UID", "").isdigit():
        entry = pwd.getpwuid(int(os.environ["SUDO_UID"]))
    else:
        entry = pwd.getpwuid(os.getuid())
    if entry.pw_uid == 0:
        raise InstallError("run through sudo from the person's own account, or pass --owner")
    return entry.pw_name, entry.pw_uid, entry.pw_gid


def _python(path):
    real = os.path.realpath(path)
    current = Path(real)
    for item in [current, *current.parents]:
        if str(item) == "/":
            break
        info = os.stat(item)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise InstallError("the worker interpreter %s is not root-owned and protected" % real)
    return real


def main(argv=None):
    parser = argparse.ArgumentParser(description="Haskap native worker identity helper")
    parser.add_argument("action", choices=("install", "uninstall", "status"))
    parser.add_argument("--dry-run", action="store_true", help="print the plan; change nothing")
    parser.add_argument("--owner", help="the person's macOS account (default: the sudo caller)")
    parser.add_argument("--slots", type=int, default=model.DEFAULT_SLOTS)
    parser.add_argument("--python", default=DEFAULT_PYTHON if os.path.exists(DEFAULT_PYTHON)
                        else "/usr/bin/python3", help="root-owned interpreter for the launcher")
    parser.add_argument("--remove-worker-data", action="store_true",
                        help="uninstall: also delete leftover worker run data")
    parser.add_argument("--render", type=Path, help="dry run: also write the files to this folder")
    parser.add_argument("--prefix", default="/", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    layout = model.Layout(args.prefix)
    try:
        if sys.platform != "darwin" and args.prefix == "/":
            raise InstallError("the worker helper is for macOS only")
        if args.action == "status":
            problems = model.installation_problems(layout, owner_uid=_owner(args)[1])
            print("installed and valid" if not problems else "\n".join(problems))
            return 0 if not problems else 1
        if not args.dry_run and os.geteuid() != 0:
            raise InstallError("administrator rights are needed: run with sudo (or use --dry-run)")
        journal = read_journal(layout)
        labels = [model.LABEL_PREFIX + str(i) for i in range(1, model.MAX_SLOTS + 1)]
        state = read_state(layout, labels)
        if args.action == "install":
            owner_name, owner_uid, owner_gid = _owner(args)
            steps = install_plan(layout, state, owner_name=owner_name, owner_uid=owner_uid,
                                 owner_gid=owner_gid, slots_count=args.slots,
                                 python=_python(args.python), journal=journal)
        else:
            nonempty = [str(p) for p in layout.workers.glob("slot*")
                        if p.is_dir() and any(p.iterdir())] if layout.workers.is_dir() else []
            steps = uninstall_plan(layout, state, journal, remove_data=args.remove_worker_data,
                                   nonempty=nonempty)
        if args.dry_run:
            print("Dry run: %s plan (nothing is changed)" % args.action)
            print_plan(steps)
            if args.render:
                for step in steps:
                    if step.write:
                        target = args.render / step.write[0].lstrip("/")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(step.write[1])
                print("Rendered files under %s" % args.render)
            return 0
        apply(steps, layout, journal=journal)
        print("Done. Restart Haskap to re-run the native readiness checks.")
        return 0
    except (InstallError, model.WorkerError, KeyError, OSError) as error:
        print("worker helper %s refused: %s" % (args.action, error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
