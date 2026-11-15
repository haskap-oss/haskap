# tests/support/release_standin.py
# Purpose: A release-download stand-in: serves a folder's files on 127.0.0.1 at their paths
#   (as a mirror of a project's release URLs), and makes the archives a release install
#   unpacks (tar.gz and zip, including ones holding a path or a link that leads out).
# Used by: tests/entries/test_release_install.py.
#
# Nothing is downloaded from the internet: an install is pointed at the stand-in with
# ``index_url`` (harness.entries.install fetches each pinned URL's path from it).
# ``requests`` lists every path the stand-in was asked for.

from __future__ import annotations

import http.server
import io
import tarfile
import threading
import urllib.parse
import zipfile
from pathlib import Path
from typing import Self


# Serves ``folder`` while used as a context manager; ``url`` is its base URL.
class Releases:

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.requests: list[str] = []

    def __enter__(self) -> Self:
        folder, seen = self.folder, self.requests

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
                seen.append(path)
                f = (folder / path.lstrip("/")).resolve()
                if folder.resolve() not in f.parents or not f.is_file():
                    self.send_error(404)
                    return
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        return self

    def __exit__(self, *exc) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    # Writes ``data`` at ``path`` under the served folder.
    # Returns: The file written.
    def put(self, path: str, data: bytes) -> Path:
        f = self.folder / path.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f


# Returns: A tar.gz holding ``files`` ({name: (bytes, mode)}) and ``links`` ({name: target},
#   symbolic links).
def tar_gz(files: dict[str, tuple[bytes, int]], links: dict[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return out.getvalue()


# Returns: A zip holding ``files`` ({name: (bytes, mode)}), each with its unix mode.
def zip_bytes(files: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, (data, mode) in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            z.writestr(info, data)
    return out.getvalue()
