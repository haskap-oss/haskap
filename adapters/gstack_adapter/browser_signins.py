# adapters/gstack_adapter/browser_signins.py
# Purpose: gstack's setup-browser-cookies in a Haskap run: the sign-ins of the sites the person
#   chose, from a browser on this computer, given to the run as gstack's own import reads them.
#   gstack (unmodified) reads a Chromium-family browser's cookie database at its usual place under
#   the home and its key from the system's keyring (`secret-tool` on Linux, `security` on macOS:
#   browse/src/cookie-import-browser.ts). A run's jail has neither the person's browser folder nor
#   the keyring, so before a run Haskap reads here, on this computer, only the cookies of the
#   chosen sites of the chosen profile, and gives the jail a copy of that profile's database
#   holding those alone, each value encrypted again (unchanged) with a key made for the run, at
#   the place gstack reads it, and stand-ins for `secret-tool` and `security` (shim/) that answer
#   only that browser's lookup with the run's key. The person's own keyring password, and every
#   other site's cookies, never enter the run; the copy is removed when the run ends.
# Used by: harness.entries.broker (prepare, on every run of a host that uses gstack, on this
#   computer), harness.ui.entries_routes (the entry's Setup: profiles, sites, choose, forget),
#   tests/entries/test_gstack_browser_signins.py.
#
# Browsers, as gstack's registry has them for Linux and macOS (BROWSER_REGISTRY: its folder under
# ~/.config or ~/Library/Application Support, its keyring entry and libsecret application).
# Encryption, as gstack decrypts it: a value is "v10" or "v11" and AES-128-CBC with 16 spaces as
# its IV and a PBKDF2-SHA1 key of 16 bytes, salt "saltysalt": on Linux v10's password "peanuts"
# (1 iteration) and v11's the keyring's (1 iteration); on macOS v10's the Keychain's (1003). The
# copy's values are v11 (Linux) or v10 (macOS) under the run's own password, their plaintext as
# the browser had it (with its 32-byte prefix, which gstack drops).

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.runtime import file_lock

# (name, folder on macOS, keyring entry, folder on Linux, libsecret application), as gstack's.
BROWSERS = (
    ("Comet", "Comet", "Comet Safe Storage", None, None),
    ("Chrome", "Google/Chrome", "Chrome Safe Storage", "google-chrome", "chrome"),
    ("Chromium", "chromium", "Chromium Safe Storage", "chromium", "chromium"),
    ("Arc", "Arc/User Data", "Arc Safe Storage", None, None),
    ("Brave", "BraveSoftware/Brave-Browser", "Brave Safe Storage", "BraveSoftware/Brave-Browser",
     "brave"),
    ("Edge", "Microsoft Edge", "Microsoft Edge Safe Storage", "microsoft-edge", "microsoft-edge"),
)
FOLDER = "browser-signins"
# The environment variable naming the folder of the run's key in the jail (the shims read it).
KEY_ENV = "HASKAP_BROWSER_SIGNINS"
MAX_SITES = 200
_SALT, _IV = b"saltysalt", b" " * 16


# Returns: home, or the person's own home on this computer when it is None.
def _home(home: Path | None = None) -> Path:
    return Path(home or os.path.expanduser("~"))


# Returns: "darwin" or "linux" for this computer, or "" where gstack reads no browser here.
def platform() -> str:
    return "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith(
        "linux") else ""


# Returns: The browser named ``name`` (a row of BROWSERS) that has a folder on this platform.
# Errors: ValueError for another name.
def browser(name: str) -> tuple:
    for b in BROWSERS:
        if b[0] == name and _rel(b):
            return b
    raise ValueError(f"no browser {name!r} here")


# Returns: Browser b's folder under the home on this platform (None where it has none).
def _rel(b, plat: str | None = None) -> str | None:
    plat = platform() if plat is None else plat
    return ("Library/Application Support/" + b[1]) if plat == "darwin" and b[1] else (
        ".config/" + b[3]) if plat == "linux" and b[3] else None


# Returns: Profile ``profile`` of browser b's folder under ``home``, checked to be one gstack
#   reads ("Default" or "Profile N", a single folder name).
# Errors: ValueError for any other name.
def _profile_dir(b, profile: str, home: Path) -> Path:
    if not (profile == "Default" or profile.startswith("Profile ")) or "/" in profile \
            or "\\" in profile or ".." in profile or any(ord(c) < 32 for c in profile):
        raise ValueError(f"not a browser profile: {profile!r}")
    return home / _rel(b) / profile


# Returns: The cookie database of a profile folder (Cookies, or Network/Cookies), or None.
def _database(profile_dir: Path) -> Path | None:
    for p in (profile_dir / "Cookies", profile_dir / "Network" / "Cookies"):
        if p.is_file():
            return p
    return None


# Returns: Every profile with a cookie database of each browser on this computer, as gstack
#   lists them: [{"browser", "profile", "label"}], the label the browser's own name for it
#   (Local State's, else its account's email or its name in Preferences, else its folder).
def profiles(home: Path | None = None) -> list[dict]:
    home = _home(home)
    out = []
    for b in BROWSERS:
        rel = _rel(b)
        if not rel or not (home / rel).is_dir():
            continue
        names = {}
        try:
            names = json.loads((home / rel / "Local State").read_text(encoding="utf-8"))[
                "profile"]["info_cache"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        found = []
        for d in sorted((home / rel).iterdir()):
            if not d.is_dir() or not (d.name == "Default" or d.name.startswith("Profile ")):
                continue
            if _database(d) is None:
                continue
            label = d.name
            try:
                prefs = json.loads((d / "Preferences").read_text(encoding="utf-8"))
                label = ((prefs.get("account_info") or [{}])[0].get("email")
                         or (prefs.get("profile") or {}).get("name") or label)
            except (OSError, ValueError, AttributeError, IndexError, TypeError):
                pass
            current = (names.get(d.name) or {}).get("name") if isinstance(names, dict) else None
            if isinstance(current, str) and current.strip():
                label = current.strip()
            found.append({"browser": b[0], "profile": d.name, "label": str(label)})
        found.sort(key=lambda p: (p["profile"] != "Default", p["profile"]))
        out += found
    return out


# Opens a copy of database ``db`` (with its -wal and -shm, as gstack reads one the browser may
#   have open) in a private temporary folder. Returns: (the connection, the folder to remove).
def _open_copy(db: Path) -> tuple[sqlite3.Connection, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="haskap-cookies-"))
    os.chmod(tmp, 0o700)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db) + suffix)
        if src.is_file():
            shutil.copyfile(src, tmp / ("Cookies" + suffix))
            os.chmod(tmp / ("Cookies" + suffix), 0o600)
    return sqlite3.connect(tmp / "Cookies"), tmp


# Returns: A site as gstack names it (no leading or trailing dot, lower case).
def site_of(host_key: str) -> str:
    return str(host_key or "").strip().strip(".").lower()


# Returns: The sites of profile ``profile`` of browser ``name`` with their cookies' count, most
#   first: [{"site", "cookies"}] (a site's own cookies and those for its subdomains, ".site",
#   together, as gstack imports them). Nothing is decrypted.
# Errors: ValueError for an unknown browser or profile, or a database that cannot be read.
def sites(name: str, profile: str, home: Path | None = None) -> list[dict]:
    home = _home(home)
    db = _database(_profile_dir(browser(name), profile, home))
    if db is None:
        raise ValueError(f"{name} has no cookies in {profile}")
    con, tmp = _open_copy(db)
    try:
        rows = con.execute("SELECT host_key, COUNT(*) FROM cookies GROUP BY host_key").fetchall()
    except sqlite3.Error as exc:
        raise ValueError(f"{name}'s cookies could not be read ({exc})") from exc
    finally:
        con.close()
        file_lock.rmtree(tmp, ignore_errors=True)
    count: dict[str, int] = {}
    for host, n in rows:
        s = site_of(host)
        if s:
            count[s] = count.get(s, 0) + int(n)
    return [{"site": s, "cookies": n} for s, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))]


# ------------------------------------------------------------------ the person's choice

# Returns: Where entry ``entry_id``'s choice is kept (in Haskap's state, private to the person).
def choice_path(entry_id: str) -> Path:
    from harness import paths

    return paths.state_dir() / FOLDER / f"{entry_id}.json"


# Returns: Entry ``entry_id``'s choice ({"browser", "profile", "label", "sites"}), or None.
def chosen(entry_id: str) -> dict | None:
    try:
        d = json.loads(choice_path(entry_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("sites") else None


# Saves entry ``entry_id``'s choice: the sites of profile ``profile`` of browser ``name`` whose
#   sign-ins its runs are given, and checks now that their cookies can be read here.
# Returns: {"browser", "profile", "label", "sites", "readable", "cookies", "problem"}: how many of
#   the chosen sites' cookies Haskap could decrypt, and why not all (_read: "", "keyring" or
#   "format").
# Errors: ValueError for an unknown browser or profile, no site, or a site it does not have.
def choose(entry_id: str, name: str, profile: str, picked: list[str],
           home: Path | None = None) -> dict:
    have = {s["site"] for s in sites(name, profile, home)}
    picked = sorted({site_of(s) for s in picked or [] if site_of(s)})
    if not picked:
        raise ValueError("choose at least one site")
    if len(picked) > MAX_SITES:
        raise ValueError(f"choose at most {MAX_SITES} sites")
    missing = [s for s in picked if s not in have]
    if missing:
        raise ValueError(f"{name}'s {profile} has no cookies for {', '.join(missing[:5])}")
    label = next((p["label"] for p in profiles(home)
                  if p["browser"] == name and p["profile"] == profile), profile)
    keep = {"browser": name, "profile": profile, "label": label, "sites": picked}
    where = choice_path(entry_id)
    where.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(where.parent, 0o700)
    tmp = where.with_name(f".{where.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(keep, fh)
    os.replace(tmp, where)
    rows, problem = _read(keep, home)
    return {**keep, "readable": sum(1 for r in rows if r[1] is not None),
            "cookies": len(rows), "problem": problem}


# Forgets entry ``entry_id``'s choice: its runs are given no sign-ins.
def forget(entry_id: str) -> None:
    choice_path(entry_id).unlink(missing_ok=True)


# ------------------------------------------------------------------ keys

# Returns: The 16-byte key of ``password`` after ``iterations`` of PBKDF2-SHA1, as Chromium's.
def derive(password: str | bytes, iterations: int) -> bytes:
    pw = password.encode() if isinstance(password, str) else password
    return hashlib.pbkdf2_hmac("sha1", pw, _SALT, iterations, 16)


# Returns: The keyring's password of browser b on this computer (gstack's lookups, in its
#   order), or None when there is none or it cannot be read. On macOS the Keychain asks the
#   person, as it does when gstack itself reads it.
def keyring_password(b) -> str | None:
    if platform() == "darwin":
        tries = [["security", "find-generic-password", "-s", b[2], "-w"]]
    else:
        tries = [["secret-tool", "lookup", "Title", b[2]]]
        if b[4]:
            tries += [["secret-tool", "lookup", "xdg:schema", schema, "application", b[4]]
                      for schema in ("chrome_libsecret_os_crypt_password_v2",
                                     "chrome_libsecret_os_crypt_password")]
    for cmd in tries:
        if shutil.which(cmd[0]) is None:
            return None
        try:
            got = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if got.returncode == 0 and got.stdout.strip():
            return got.stdout.strip()
    return None


# Returns: AES-128-CBC of ``plain`` (PKCS#7 padded) under key, with Chromium's IV.
def encrypt(key: bytes, plain: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    p = padding.PKCS7(128).padder()
    e = Cipher(algorithms.AES(key), modes.CBC(_IV)).encryptor()
    return e.update(p.update(plain) + p.finalize()) + e.finalize()


# Returns: The plaintext of AES-128-CBC ``data`` under key, with Chromium's IV.
# Errors: ValueError when it does not decrypt.
def decrypt(key: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    d = Cipher(algorithms.AES(key), modes.CBC(_IV)).decryptor()
    u = padding.PKCS7(128).unpadder()
    return u.update(d.update(data) + d.finalize()) + u.finalize()


# Returns: (each of the chosen sites' cookies: (rowid, its plaintext, or None when it is not
#   encrypted (its value is plain) or could not be decrypted, with whether it was plain), why some
#   could not be decrypted: "" when all could, "keyring" when their key is in the keyring, which
#   could not be read here, "format" when they are not in a form gstack reads either), read from a
#   copy of the chosen profile's database.
def _read(keep: dict, home: Path | None = None, db: Path | None = None) -> tuple[list, str]:
    home = _home(home)
    b = browser(keep["browser"])
    db = db or _database(_profile_dir(b, keep["profile"], home))
    if db is None:
        return [], f"{keep['browser']} has no cookies in {keep['profile']} any more"
    con, tmp = _open_copy(db)
    try:
        rows = _chosen_rows(con, keep["sites"])
    finally:
        con.close()
        file_lock.rmtree(tmp, ignore_errors=True)
    keys: dict[str, bytes] = {}
    if platform() == "linux":
        keys["v10"] = derive("peanuts", 1)
    password = None
    if any(ev[:3] in (b"v10", b"v11") for _r, _v, ev in rows if not _v):
        password = keyring_password(b)
    if password:
        if platform() == "darwin":
            keys["v10"] = derive(password, 1003)
        else:
            keys["v11"] = derive(password, 1)
    out, failed = [], 0
    for rowid, value, ev in rows:
        if value or not ev:
            out.append((rowid, b"", True))
            continue
        key = keys.get(bytes(ev[:3]).decode("latin-1"))
        try:
            if key is None:
                raise ValueError("no key")
            out.append((rowid, decrypt(key, bytes(ev[3:])), False))
        except ValueError:
            out.append((rowid, None, False))
            failed += 1
    # Why some could not be decrypted: their key is in the keyring, which could not be read here
    # (on Linux with secret-tool, libsecret's), or they are not in a form gstack reads either.
    problem = "" if not failed else "keyring" if password is None else "format"
    return out, problem


# Returns: [(rowid, value, encrypted_value)] of the cookies of ``picked`` sites in con.
def _chosen_rows(con: sqlite3.Connection, picked: list[str]) -> list:
    hosts = sorted({h for s in picked for h in (s, "." + s)})
    q = ",".join("?" * len(hosts))
    return con.execute(f"SELECT rowid, value, encrypted_value FROM cookies WHERE host_key IN ({q})",
                       hosts).fetchall()


# ------------------------------------------------------------------ the run

# Makes what a run of entry ``entry_id`` is given, in ``out`` (a new private folder, removed by
#   the caller when the run ends), for a jail whose home is ``home``: the chosen profile's
#   database with the chosen sites' cookies alone, each encrypted again with the run's own key,
#   its Local State naming that profile alone, and the key for the shims.
# Returns: (the jail arguments binding them read-only at gstack's places under ``home``, the
#   environment for the shims), or ([], {}) when the person chose nothing.
def prepare(entry_id: str, out: Path, home: Path, *, host_home: Path | None = None
            ) -> tuple[list[tuple[str, ...]], dict[str, str]]:
    keep = chosen(entry_id)
    if keep is None or not platform():
        return [], {}
    try:
        b = browser(keep["browser"])
        db = _database(_profile_dir(b, keep["profile"], _home(host_home)))
    except ValueError:
        return [], {}
    if db is None:
        return [], {}
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    os.chmod(out, 0o700)
    rel = _rel(b)
    browser_dir = out / "browser"
    (browser_dir / keep["profile"]).mkdir(parents=True)
    rows, _problem = _read(keep, host_home, db)
    password = secrets.token_urlsafe(24)
    mac = platform() == "darwin"
    prefix, key = (b"v10", derive(password, 1003)) if mac else (b"v11", derive(password, 1))
    # The copy: the profile's database as the browser keeps it, every other cookie deleted.
    src, tmp = _open_copy(db)
    target = browser_dir / keep["profile"] / "Cookies"
    try:
        dst = sqlite3.connect(target)
        with dst:
            src.backup(dst)
        keepids = {r[0] for r in rows if r[1] is not None or r[2]}
        ids = [r[0] for r in dst.execute("SELECT rowid FROM cookies")]
        dst.executemany("DELETE FROM cookies WHERE rowid = ?",
                        [(i,) for i in ids if i not in keepids])
        dst.executemany("UPDATE cookies SET encrypted_value = ? WHERE rowid = ?",
                        [(prefix + encrypt(key, plain), rowid) for rowid, plain, was_plain in rows
                         if plain is not None and not was_plain])
        dst.commit()
        dst.execute("VACUUM")
        dst.close()
    finally:
        src.close()
        file_lock.rmtree(tmp, ignore_errors=True)
    os.chmod(target, 0o600)
    (browser_dir / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {keep["profile"]: {"name": keep.get("label") or keep[
            "profile"]}}}}), encoding="utf-8")
    # The key the shims answer with: the browser's keyring entry, its libsecret application and
    # the run's password, one a line.
    keys = out / "key"
    keys.mkdir()
    (keys / "key").write_text(f"{b[2]}\n{b[4] or ''}\n{password}\n", encoding="utf-8")
    os.chmod(keys / "key", 0o600)
    inside_keys = home / ".cache" / "haskap-browser-signins"
    binds = [("--ro-bind", str(browser_dir), str(home / rel)),
             ("--ro-bind", str(keys), str(inside_keys))]
    return binds, {KEY_ENV: str(inside_keys)}
