# tests/entries/test_optional_data.py
# Purpose: Checks an entry's optional data sets (manifest install.optional_data,
#   harness.entries.install.fetch_optional and optional_ready): fetched into Haskap's data store
#   only when asked for, each file checked against its sha256 and size, laid out under its own
#   names in a folder of its own with its marker written last, taken from the store the next
#   time without a download; a file that is not the pinned one is refused and nothing is marked;
#   a set's files are plain files or archives inside it, an archive unpacked into its folder.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded: the fetch is a stand-in that serves the bytes of each URL.

from __future__ import annotations

import hashlib
import io
import zipfile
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
    for unpack in ("deb", "gz"):
        with pytest.raises(ValueError):
            OptionalData(why="x", files=(Download(url="https://e.test/x", sha256="0" * 64,
                                                  unpack=unpack, to="x"),))
