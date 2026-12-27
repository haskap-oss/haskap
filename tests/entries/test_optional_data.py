# tests/entries/test_optional_data.py
# Purpose: Checks an entry's optional data sets (manifest install.optional_data,
#   harness.entries.install.fetch_optional and optional_ready): fetched into Haskap's data store
#   only when asked for, each file checked against its sha256 and size, laid out under its own
#   names in a folder of its own with its marker written last, taken from the store the next
#   time without a download; a file that is not the pinned one is refused and nothing is marked;
#   a set's files are plain files or archives inside it, an archive unpacked into its folder;
#   on Windows each is a copy that inherits its folder's access list.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded: the fetch is a stand-in that serves the bytes of each URL.

from __future__ import annotations

import hashlib
import io
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import install
from harness.entries.manifest import Download, OptionalData

BYTES = {"https://example.test/a.bin": b"weights" * 100, "https://example.test/c.json": b"{}"}


# Returns: The bytes of a zip holding dic/sys.dic and dic/dicrc (a dictionary's one archive).
def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("dic/sys.dic", b"dictionary")
        z.writestr("dic/dicrc", b"; rc")
    return buf.getvalue()


BYTES["https://example.test/dic.zip"] = _zip_bytes()


def _entry(files):
    data = OptionalData(why="A larger model.", files=tuple(files))
    return SimpleNamespace(id="demo", manifest=SimpleNamespace(
        name="Demo", install=SimpleNamespace(optional_data={"big": data})))


def _file(url, to, body=None):
    body = BYTES[url] if body is None else body
    return Download(url=url, sha256=hashlib.sha256(body).hexdigest(), size=len(body),
                    unpack="file", to=to)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    asked = []

    class Answer(io.BytesIO):
        headers: ClassVar[dict] = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(request, timeout=0):
        asked.append(request.full_url)
        return Answer(BYTES[request.full_url])

    # Only the download is stood in: install's own checks (size, sha256) run on what it got.
    monkeypatch.setattr(install.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(install.mirror, "file_url", lambda sha256: "")
    return asked


def test_a_set_is_fetched_once_checked_and_laid_out(store):
    e = _entry([_file("https://example.test/a.bin", "Model/a.bin"),
                _file("https://example.test/c.json", "Model/c.json")])
    assert install.optional_ready(e, "big") is None
    where = install.fetch_optional(e, "big")
    assert (where / "Model" / "a.bin").read_bytes() == BYTES["https://example.test/a.bin"]
    assert (where / install.OPTIONAL_MARK).read_text(encoding="utf-8").startswith("A larger model.")
    assert install.optional_ready(e, "big") == where and len(store) == 2
    # The next time: from the store, nothing fetched again.
    assert install.fetch_optional(e, "big") == where and len(store) == 2
    with pytest.raises(install.InstallError, match="no optional data named"):
        install.fetch_optional(e, "other")


# On Windows: a set's file is a copy of the store's, not a hard link (one file's access list
# would be every installation's and the store's, so one jail's grant and revoke would reach
# another's), and the store's file and the copy inherit their folders' access lists (the
# download's private temporary folder, made by mkdtemp, inherits nothing, and a rename keeps
# its list), so a jail's grant on a folder around them reaches them.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_on_windows_its_files_are_copies_inheriting_their_folders_access(store, monkeypatch):
    from harness.platform.windows import windows_sandbox

    # (Its download copied out of the store's incoming folder into the temporary one, as where
    # a hard link cannot be made, so the stored file is one made in the temporary folder.)
    def no_link(*_a, **_k):
        raise OSError("no hard links here")

    monkeypatch.setattr(install.os, "link", no_link)
    # The store lets every container read what it holds (an entry inherited by all of it).
    install.data_store().mkdir(parents=True)
    windows_sandbox.grant(str(install.data_store()), windows_sandbox.ALL_APP_PACKAGES, "read")
    e = _entry([_file("https://example.test/a.bin", "Model/a.bin")])
    where = install.fetch_optional(e, "big")
    laid = where / "Model" / "a.bin"
    kept = install.data_store() / hashlib.sha256(BYTES["https://example.test/a.bin"]).hexdigest()
    assert kept.is_file() and laid.stat().st_nlink == 1 and kept.stat().st_nlink == 1
    for f in (laid, kept):
        assert not windows_sandbox.dacl_sddl(str(f)).startswith("D:P")
        assert windows_sandbox.readable_by_every_container(str(f)), \
            windows_sandbox.dacl_sddl(str(f))
    with pytest.raises(PermissionError):
        laid.write_bytes(b"x")


def test_a_file_that_is_not_the_pinned_one_is_refused_and_nothing_is_marked(store):
    e = _entry([_file("https://example.test/a.bin", "Model/a.bin", body=b"something else")])
    with pytest.raises(install.InstallError):
        install.fetch_optional(e, "big")
    assert install.optional_ready(e, "big") is None


def test_an_archive_is_unpacked_into_its_folder_and_ready_once_marked(store):
    body = BYTES["https://example.test/dic.zip"]
    e = _entry([Download(url="https://example.test/dic.zip",
                         sha256=hashlib.sha256(body).hexdigest(), size=len(body),
                         unpack="zip", to="unidic", strip=1)])
    assert install.optional_ready(e, "big") is None
    where = install.fetch_optional(e, "big")
    assert (where / "unidic" / "sys.dic").read_bytes() == b"dictionary"
    assert (where / "unidic" / "dicrc").is_file()
    assert install.optional_ready(e, "big") == where and len(store) == 1
    assert install.fetch_optional(e, "big") == where and len(store) == 1


def test_a_sets_files_are_plain_files_inside_it():
    for to in ("/etc/x", "../x", ""):
        with pytest.raises(ValueError):
            OptionalData(why="x", files=(Download(url="https://e.test/x", sha256="0" * 64,
                                                  unpack="file", to=to),))
    for unpack in ("gz",):
        with pytest.raises(ValueError):
            OptionalData(why="x", files=(Download(url="https://e.test/x", sha256="0" * 64,
                                                  unpack=unpack, to="x"),))


# On Windows: a new installation, made in a staging folder that mkdtemp keeps to this user alone
# (its access list inheriting nothing) and renamed into place, inherits the list of the folder
# it is put in, with everything in it: a jail's grant on a folder around it, or every
# container's entry there, reaches its files.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_on_windows_an_installation_inherits_where_it_is_put(tmp_path, monkeypatch):
    import tempfile

    from harness.platform.windows import windows_sandbox

    entries = tmp_path / "entries"
    (entries / "demo").mkdir(parents=True)
    windows_sandbox.grant(str(entries), windows_sandbox.ALL_APP_PACKAGES, "read")
    work = Path(tempfile.mkdtemp(dir=entries / "demo")) / "work"
    (work / "assets").mkdir(parents=True)
    (work / "assets" / "model.bin").write_bytes(b"weights")
    assert windows_sandbox.dacl_sddl(str(work.parent)).startswith("D:P")
    dest = entries / "demo" / "pin"
    monkeypatch.setattr(install, "install_dir", lambda _e: dest)
    monkeypatch.setattr(install, "own_installed", lambda _e: None)
    install._replace(SimpleNamespace(id="demo"), work, dest)
    for f in (dest, dest / "assets", dest / "assets" / "model.bin"):
        assert not windows_sandbox.dacl_sddl(str(f)).startswith("D:P")
        assert windows_sandbox.readable_by_every_container(str(f)), \
            windows_sandbox.dacl_sddl(str(f))
def test_two_fetches_of_one_set_at_once_fetch_it_once(store):
    # A run and the Catalog asking for one set at once: one builds it (in staging,
    # renamed in whole), the other waits and finds it ready; nothing is fetched
    # twice and neither finds the folder half rebuilt.
    e = _entry([_file("https://example.test/a.bin", "Model/a.bin"),
                _file("https://example.test/c.json", "Model/c.json")])
    got, errors = [], []

    def fetch():
        try:
            got.append(install.fetch_optional(e, "big"))
        except BaseException as exc:            # noqa: BLE001 - reported below
            errors.append(exc)

    workers = [threading.Thread(target=fetch) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=30)
    assert not errors and len(got) == 2 and got[0] == got[1]
    assert install.optional_ready(e, "big") == got[0]
    assert (got[0] / "Model" / "a.bin").read_bytes() == BYTES["https://example.test/a.bin"]
    assert len(store) == 2
    assert not list(got[0].parent.glob(f".{got[0].name}.building-*"))
    assert not list(got[0].parent.glob(f".{got[0].name}.replaced-*"))
