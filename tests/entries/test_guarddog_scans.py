# tests/entries/test_guarddog_scans.py
# Purpose: Checks GuardDog's scans by name and archive as its own CLI runs them: a task's
#   package: lines for every ecosystem its CLI scans by name (crates and rubygems too) and an
#   archive's https URL (its `guarddog <ecosystem> scan <url>`), each run by its own CLI in a
#   process of its own; its --zip-password (an encrypted .zip of the working copy unpacked and
#   scanned) and --metadata (one package's metadata, its metadata rules on) from guarddog:
#   lines. Jailed through Haskap's entry broker; the registry scans reach the real crates.io,
#   RubyGems and PyPI only with HASKAP_LIVE_PROVIDER_TESTS=1.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where GuardDog is
#   not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.guarddog_adapter import runner as mod
from harness.entries import registry
from harness.entries.contract import RunContext
from tests.entries.test_scanner_entries import _ready, _results, scan

jailed = pytest.mark.skipif(not _ready("guarddog"),
                            reason="GuardDog is not installed here, or no sandbox")
live = pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                          reason="reaches the real registries (HASKAP_LIVE_PROVIDER_TESTS=1)")


def _ctx(tmp_path: Path, task: str) -> RunContext:
    e = registry.get("guarddog")
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=tmp_path / "inst", workspace=tmp_path,
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": tmp_path / "task.md"}, connection="api_key", model="",
                      proxy_port=0, proxy_token="")


def test_package_lines_name_every_ecosystem_its_cli_scans_and_archive_urls(tmp_path):
    got = mod.remote_packages(_ctx(tmp_path, (
        "package: crates serde 1.0.0\npackage: rubygems rails\n"
        "package: pypi https://github.com/o/r/blob/main/dist/x-1.0.whl\n"
        "package: npm https://downloads.example.org/x-1.0.tgz\n")))
    assert [(p["ecosystem"], p["name"], p["version"]) for p in got] == [
        ("crates", "serde", "1.0.0"), ("rubygems", "rails", None),
        ("pypi", "https://github.com/o/r/blob/main/dist/x-1.0.whl", None),
        ("npm", "https://downloads.example.org/x-1.0.tgz", None)]
    # An archive's host is reached for that run alone (a /blob/ page's file from GitHub's raw
    # host, as its CLI turns it).
    assert mod.remote_hosts(got) == ("raw.githubusercontent.com", "downloads.example.org")
    # An http:// archive's host on port 80 too (LaunchPlan.http_hosts); an S3 path's bucket
    # hosts and STS, in the account's region.
    more = mod.remote_packages(_ctx(tmp_path, (
        "package: pypi http://mirror.example.org/x-1.0.whl\n"
        "package: pypi s3://my-bucket/dist/x-1.0.whl\n")))
    assert mod.http_hosts(more) == ("mirror.example.org",)
    assert mod.remote_hosts(more, "eu-west-1") == (
        "mirror.example.org", "my-bucket.s3.amazonaws.com",
        "my-bucket.s3.eu-west-1.amazonaws.com", "s3.amazonaws.com",
        "s3.eu-west-1.amazonaws.com", "sts.amazonaws.com", "sts.eu-west-1.amazonaws.com")
    for bad in ("package: pypi http://example.org:8080/x.whl\n",
                "package: pypi s3://Bad_Bucket/x\n", "package: pypi s3://b..x/y\n",
                "package: pypi s3://my-bucket/x 1.0\n",
                "package: pypi https://example.org/x.whl 1.0\n",
                "package: pypi https://user:pw@example.org/x.whl\n",
                "package: maven junit\n"):
        with pytest.raises(ValueError):
            mod.remote_packages(_ctx(tmp_path, bad))


def test_a_package_line_may_name_a_folder_of_the_working_copy_or_library(tmp_path):
    # A folder the line names is scanned in place (guarddog <ecosystem> scan <folder>), with
    # its absolute path in the jail and a uri that is its own path, not the jail's.
    (tmp_path / "triage" / "sneaky").mkdir(parents=True)
    got = mod.remote_packages(_ctx(tmp_path, "package: pypi ./triage\n"))
    assert got == [{"ecosystem": "pypi", "name": str((tmp_path / "triage").resolve()),
                    "version": None, "local": True, "uri": "pypi:triage"}]
    # A local folder needs no network, so it adds no host (unlike an archive URL or an
    # extension's Marketplace).
    assert mod.remote_hosts(got) == () and mod.http_hosts(got) == ()
    # An extension folder is a local scan too (no Marketplace look-up).
    (tmp_path / "ext").mkdir()
    ext = mod.remote_packages(_ctx(tmp_path, "package: extension ext\n"))
    assert ext[0]["local"] and mod.remote_hosts(ext) == ()
    # A bare name that is not a folder stays a registry package.
    reg = mod.remote_packages(_ctx(tmp_path, "package: pypi requests\n"))
    assert reg == [{"ecosystem": "pypi", "name": "requests", "version": None}]
    # A folder of the person's Library resolves there too.
    lib = tmp_path / "lib"
    (lib / "vendored").mkdir(parents=True)
    ctx = dataclasses.replace(_ctx(tmp_path, "package: npm vendored\n"),
                              inputs={"task": tmp_path / "task.md", "library": lib})
    out = mod.remote_packages(ctx)
    assert out[0] == {"ecosystem": "npm", "name": str((lib / "vendored").resolve()),
                      "version": None, "local": True, "uri": "npm:vendored"}


def test_a_verify_line_checks_a_dependency_file_by_a_non_default_name(tmp_path):
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements" / "base.txt").write_text("requests==2.19.0\n")
    ctx = _ctx(tmp_path, "verify: pypi requirements/base.txt\n")
    assert mod.verify_lines(ctx, ctx.workspace, None) == [
        {"ecosystem": "pypi", "path": str((tmp_path / "requirements" / "base.txt").resolve()),
         "uri": "requirements/base.txt"}]
    # github_action is spelled as GuardDog's enum does (github-action).
    (tmp_path / "ci.yml").write_text("on: push\n")
    got = mod.verify_lines(_ctx(tmp_path, "verify: github_action ci.yml\n"), ctx.workspace, None)
    assert got[0]["ecosystem"] == "github-action"
    # A file of the person's Library is read too.
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "prod.txt").write_text("flask==1.0\n")
    assert mod.verify_lines(_ctx(tmp_path, "verify: pypi prod.txt\n"), ctx.workspace, lib)[0][
        "uri"] == "prod.txt"
    for bad in ("verify: maven pom.xml\n", "verify: pypi missing.txt\n", "verify: pypi\n"):
        with pytest.raises(ValueError):
            mod.verify_lines(_ctx(tmp_path, bad), ctx.workspace, None)


def test_guarddog_lines_give_its_metadata_and_zip_password(tmp_path):
    rules, _settings = mod.guarddog_options(["--zip-password", "s3cret", "--metadata=m.json",
                                             "-x", "typosquatting"])
    assert rules == {"rules": [], "exclude": ["typosquatting"], "zip_password": "s3cret",
                     "metadata": "m.json"}
    with pytest.raises(ValueError, match="standard input"):
        mod.guarddog_options(["--zip-password", "-"])
    # Its metadata is one package's: a file of the working copy, with one package scanned.
    (tmp_path / "m.json").write_text('{"info": {"name": "x"}}', encoding="utf-8")
    one = [{"ecosystem": "pypi", "path": str(tmp_path / "x.whl"), "uri": "x.whl"}]
    assert mod.metadata_file(tmp_path, None, "m.json", one, []) == str(tmp_path / "m.json")
    with pytest.raises(ValueError, match="2 packages"):
        mod.metadata_file(tmp_path, None, "m.json", one * 2, [])
    with pytest.raises(ValueError, match="not a file"):
        mod.metadata_file(tmp_path, None, "../m.json", one, [])


# Returns: A working copy holding one Python package whose code runs base64-decoded code, as
#   an encrypted .zip (its password given), inert: never run.
def _encrypted(ws: Path, password: str) -> None:
    src = ws.parent / "pkg"
    (src / "sneaky").mkdir(parents=True)
    (src / "sneaky" / "__init__.py").write_text(
        "import base64\n" + "ex" + "ec(base64.b64decode('cHJpbnQoMSk='))\n", encoding="utf-8")
    ws.mkdir()
    if shutil.which("zip") is None:
        # (No zip program, as on Windows: the same archive, written here.)
        _zipcrypto(ws / "sneaky-1.0.zip", src, password)
        return
    subprocess.run(["zip", "-q", "-r", "-P", password, str(ws / "sneaky-1.0.zip"), "sneaky"],
                   cwd=src, check=True)


# Writes ``dest``: an archive of each file below ``src`` (by its path from ``src``), stored and
#   encrypted with ``password`` in PKWARE's traditional encryption, as `zip -P` writes it.
def _zipcrypto(dest: Path, src: Path, password: str) -> None:
    import secrets
    import struct
    import zlib

    def crc(k: int, b: int) -> int:
        return ~zlib.crc32(bytes([b]), ~k & 0xFFFFFFFF) & 0xFFFFFFFF

    def encrypt(data: bytes) -> bytes:
        keys = [0x12345678, 0x23456789, 0x34567890]

        def update(b: int) -> None:
            keys[0] = crc(keys[0], b)
            keys[1] = ((keys[1] + (keys[0] & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
            keys[2] = crc(keys[2], keys[1] >> 24)

        for b in password.encode():
            update(b)
        out = bytearray()
        for b in data:
            t = keys[2] | 2
            out.append(b ^ (((t * (t ^ 1)) >> 8) & 0xFF))
            update(b)
        return bytes(out)

    local, central = bytearray(), bytearray()
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        name, data = f.relative_to(src).as_posix().encode(), f.read_bytes()
        check = zlib.crc32(data)
        body = encrypt(secrets.token_bytes(11) + bytes([check >> 24]) + data)
        head = struct.pack("<HHHHHIIIHH", 20, 1, 0, 0, 0x21, check, len(body), len(data),
                           len(name), 0)
        central += b"PK\x01\x02" + struct.pack("<H", 20) + head + struct.pack(
            "<HHHII", 0, 0, 0, 0, len(local)) + name
        local += b"PK\x03\x04" + head + name + body
    n = central.count(b"PK\x01\x02")
    dest.write_bytes(bytes(local + central) + b"PK\x05\x06" + struct.pack(
        "<HHHHIIH", 0, 0, n, n, len(central), len(local), 0))


@jailed
def test_an_encrypted_archive_is_scanned_with_its_zip_password(tmp_path):
    ws = tmp_path / "ws"
    _encrypted(ws, "s3cret")
    task = tmp_path / "task.md"
    task.write_text("guarddog: --zip-password s3cret\n", encoding="utf-8")
    outcome, out, _gate = scan("guarddog", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    errors = [r for r in _results(out) if r["level"] == "error"]
    assert any(r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
               == "sneaky-1.0.zip" for r in errors), _results(out)
    # Without it, its unpacking refuses the archive, as its CLI does.
    import shutil

    plain = tmp_path / "plain"
    shutil.copytree(ws, plain / "ws")
    outcome, out, _gate = scan("guarddog", plain / "ws", plain)
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [row] = report["packages"]
    assert row["result"].get("errors"), row


@jailed
def test_its_metadata_file_turns_its_metadata_rules_on_for_a_local_scan(tmp_path):
    ws = tmp_path / "ws"
    _encrypted(ws, "pw")
    # A name one letter from a top package's (its typosquatting rule, a metadata rule).
    (ws / "meta.json").write_text(json.dumps({"info": {
        "name": "reqeusts", "version": "1.0", "author_email": "a@example.org"},
        "releases": {"1.0": []}}), encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("guarddog: --zip-password pw --metadata meta.json -r typosquatting\n", encoding="utf-8")
    outcome, out, _gate = scan("guarddog", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [row] = report["packages"]
    # Its metadata rule ran on the metadata given.
    assert row["result"]["results"].get("typosquatting"), row
    # Without it, no metadata rule runs on a local scan, as its CLI has it.
    import shutil

    plain = tmp_path / "plain"
    shutil.copytree(ws, plain / "ws")
    (plain / "task.md").write_text("guarddog: --zip-password pw -r typosquatting\n", encoding="utf-8")
    outcome, out, _gate = scan("guarddog", plain / "ws", plain,
                               inputs={"task": plain / "task.md"})
    [row] = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))["packages"]
    assert not row["result"]["results"].get("typosquatting"), row


@live
@jailed
@pytest.mark.parametrize("line", ["package: crates serde 1.0.0",
                                  "package: rubygems rake 13.2.1"])
def test_it_scans_crates_and_rubygems_packages_by_name(tmp_path, line):
    from harness.entries import way_out

    task = tmp_path / "task.md"
    task.write_text(line + "\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    hosts = registry.get("guarddog").manifest.network.hosts
    outcome, out, gate = scan("guarddog", tmp_path / "ws", tmp_path,
                              inputs={"task": task},
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [row] = report["packages"]
    assert not row["result"].get("errors"), row
    assert "results" in row["result"] and gate.reached(), (row, gate.reached())


@live
@jailed
def test_it_scans_an_archive_by_its_url(tmp_path):
    from harness.entries import way_out

    url = ("https://files.pythonhosted.org/packages/b7/ce/"
           "149a00dd41f10bc29e5921b496af8b574d8413afcd5e30dfa0ed46c2cc5e/six-1.17.0-py2.py3-"
           "none-any.whl")
    task = tmp_path / "task.md"
    task.write_text(f"package: pypi {url}\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    hosts = registry.get("guarddog").manifest.network.hosts
    outcome, out, gate = scan("guarddog", tmp_path / "ws", tmp_path,
                              inputs={"task": task},
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [row] = report["packages"]
    assert row["uri"] == url and not row["result"].get("errors"), row
    assert "files.pythonhosted.org:443" in gate.reached(), gate.reached()


# Its lists of popular packages are kept in its home across runs, as its resources folder keeps
# them without Haskap: one it refreshed is kept; one older than its release's is replaced.
def test_its_popular_package_lists_are_kept_in_its_home(tmp_path, monkeypatch):
    import time

    from harness.entries import homes, install

    e = registry.get("guarddog")
    if install.installed(e) is None:
        pytest.skip("GuardDog is not installed here")
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    kept = tmp_path / "home" / "top-packages"
    kept.mkdir(parents=True)
    fresh = {"downloaded_timestamp": int(time.time()), "packages": ["left-pad"]}
    (kept / "top_npm_packages.json").write_text(json.dumps(fresh), encoding="utf-8")
    (kept / "top_pypi_packages.json").write_text(json.dumps(
        {"downloaded_timestamp": 1, "packages": []}), encoding="utf-8")
    ctx = _ctx(tmp_path, "")
    ctx = dataclasses.replace(ctx, install_dir=install.installed(e))
    (tmp_path / "scratch").mkdir()
    plan = mod.RUNNER.prepare(ctx)
    assert plan.env["GUARDDOG_TOP_PACKAGES_CACHE_LOCATION"] == str(kept) and kept in plan.rw
    assert json.loads((kept / "top_npm_packages.json").read_text(encoding="utf-8")) == fresh
    shipped = e.source_dir / "guarddog/analyzer/metadata/resources"
    assert (kept / "top_pypi_packages.json").read_bytes() == (
        shipped / "top_pypi_packages.json").read_bytes()
    assert (kept / "top_go_packages.json").is_file()


# With its lists refreshed within 30 days, a run reaches none of their hosts (GitHub's
# npm-rank, hugovk's PyPI list, ecosyste.ms), as without Haskap.
@jailed
def test_a_run_with_fresh_lists_reaches_none_of_their_hosts(tmp_path, monkeypatch):
    import time

    from harness.entries import homes, way_out

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    kept = tmp_path / "home" / "top-packages"
    kept.mkdir(parents=True)
    shipped = registry.get("guarddog").source_dir / "guarddog/analyzer/metadata/resources"
    for f in shipped.glob("*.json"):
        doc = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and "downloaded_timestamp" in doc:
            doc["downloaded_timestamp"] = int(time.time())
        (kept / f.name).write_text(json.dumps(doc), encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "node_modules" / "ok").mkdir(parents=True)
    (ws / "node_modules" / "ok" / "package.json").write_text('{"name": "ok"}\n', encoding="utf-8")
    hosts = registry.get("guarddog").manifest.network.hosts
    outcome, _out, gate = scan("guarddog", ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    seen = [*gate.reached(), *gate.refused()]
    assert not any(h in t for t in seen for h in ("github.com", "hugovk", "ecosyste.ms")), seen


# ------------------------------------------------------------------ an S3 path, jailed

BUCKET, S3_KEY, AKID = "haskap-packages", "dist/evil-helper-0.0.1.tgz", "AKIAHASKAPSTANDIN01"
S3_NAMES = (f"{BUCKET}.s3.amazonaws.com", f"{BUCKET}.s3.us-east-1.amazonaws.com",
            "s3.amazonaws.com", "s3.us-east-1.amazonaws.com", "sts.amazonaws.com",
            "sts.us-east-1.amazonaws.com")


# The bucket's hosts in the region S3 redirects it to (another than its account's).
REGION = "eu-west-2"
REGIONAL = (f"{BUCKET}.s3.{REGION}.amazonaws.com", f"s3.{REGION}.amazonaws.com")


# Returns: (a CA bundle, a TLS server context for ``names`` signed by it), in ``folder``.
def _tls(folder: Path, names: tuple[str, ...] = S3_NAMES):
    import ssl
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.now(UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap stand-in CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(1)
          .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2)
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (folder / "server.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "server.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "server.pem", folder / "server.key")
    return folder / "ca.pem", context


# A stand-in for S3 and STS over TLS on loopback (or, ``context`` None, an S3-compatible
# server over plain HTTP, MinIO's way): STS's GetCallerIdentity, and one object of BUCKET (HEAD
# and GET, virtual-host or path style); every request recorded with the host it named and
# whether it was signed with the account's key. With ``region``, the bucket is in that region:
# its account's region's hosts answer S3's PermanentRedirect (301, x-amz-bucket-region), as S3
# answers a client of another region.
def _s3(context, body: bytes, region: str = ""):
    import http.server
    import threading

    seen: list[tuple[str, str, str, bool]] = []

    class S3(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_a):
            pass

        def _reply(self, code: int, data: bytes, kind: str, extra=()) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _handle(self) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            sent = self.rfile.read(n) if n else b""
            host = (self.headers.get("Host") or "").split(":", 1)[0]
            signed = AKID in (self.headers.get("Authorization") or "")
            seen.append((self.command, host, self.path, signed))
            if host.startswith("sts.") or b"GetCallerIdentity" in sent:
                return self._reply(200, (
                    b'<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/'
                    b'2011-06-15/"><GetCallerIdentityResult><Arn>arn:aws:iam::123456789012:'
                    b'user/me</Arn><UserId>AIDAHASKAP</UserId><Account>123456789012</Account>'
                    b'</GetCallerIdentityResult><ResponseMetadata><RequestId>1</RequestId>'
                    b'</ResponseMetadata></GetCallerIdentityResponse>'), "text/xml") \
                    if b"GetCallerIdentity" in sent else self._reply(400, b"", "text/xml")
            path = self.path.split("?", 1)[0]
            if region and f".{region}." not in host and host.endswith("amazonaws.com"):
                return self._reply(301, (
                    b"<Error><Code>PermanentRedirect</Code><Message>The bucket you are "
                    b"attempting to access must be addressed using the specified endpoint."
                    b"</Message></Error>"), "application/xml",
                    [("x-amz-bucket-region", region)])
            if path in (f"/{S3_KEY}", f"/{BUCKET}/{S3_KEY}") and signed:
                return self._reply(200, body, "application/gzip", [
                    ("ETag", '"0123456789abcdef0123456789abcdef"'),
                    ("Last-Modified", "Tue, 24 Nov 2026 10:00:00 GMT")])
            return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>",
                               "application/xml")

        do_GET = do_HEAD = do_POST = do_PUT = _handle

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), S3)
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


# Runs GuardDog's scan of the object in the person's S3 bucket through Haskap's real run path,
# on the account ``saved``, its S3 and STS names (``names``) resolved by the way out to
# ``server``, the stand-in's authority ``bundle`` trusted (boto3's AWS_CA_BUNDLE, when given).
# Returns: (its Outcome, its report's one package row, the gates made).
def _s3_scan(tmp_path, monkeypatch, saved: dict, server, names, bundle):
    import shutil
    import tempfile

    from harness.entries import accounts, broker, homes, way_out
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    # The S3 and STS names reach the stand-in, here on loopback.
    init, gates = way_out.HostsGate.__init__, []

    def gate(self, *a, **kw):
        kw["resolve"] = lambda host, port: (("127.0.0.1", server.server_address[1])
                                            if host in names else (host, port))
        init(self, *a, **kw)
        gates.append(self)

    monkeypatch.setattr(way_out.HostsGate, "__init__", gate)
    trust = tmp_path / "trust"
    trust.mkdir()
    if bundle is not None:
        shutil.copyfile(bundle, trust / "ca.pem")
    load = entry_run.load_runner

    # The stand-in's CA, for this test alone (boto3's AWS_CA_BUNDLE).
    class Runner:
        def prepare(self, ctx):
            plan = load(ctx.entry).prepare(ctx)
            return dataclasses.replace(plan, ro=(*plan.ro, trust), env={
                **plan.env, **({"AWS_CA_BUNDLE": str(trust / "ca.pem")} if bundle else {})})

        def interpret(self, *a):
            return load(registry.get("guarddog")).interpret(*a)

    monkeypatch.setattr(entry_run, "load_runner",
                        lambda e: Runner() if e.id == "guarddog" else load(e))
    run = tmp_path / "run"
    (run / "ws").mkdir(parents=True)
    (run / "task.md").write_text(f"package: npm s3://{BUCKET}/{S3_KEY}\n", encoding="utf-8")

    class Checker:
        run_dir = run

        async def check(self, action, **kw):
            raise AssertionError("GuardDog runs no command to check")

    ptmp = Path(tempfile.mkdtemp(prefix="hxs3-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "guarddog", "scan", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=run / "ws", outputs_dir=run / "out",
            scratch=run / "scratch", inputs={"task": run / "task.md"}, connection="api_key",
            model="", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        server.shutdown()
    rows = json.loads((run / "out" / "guarddog.json").read_text(encoding="utf-8"))["packages"] \
        if (run / "out" / "guarddog.json").is_file() else []
    return outcome, (rows[0] if len(rows) == 1 else rows), gates


# GuardDog's scan of an object in the person's S3 bucket (package: npm s3://...), through
# Haskap's real run path: their AWS account's variables for that run alone, the bucket's S3
# hosts and STS through the jail's way out, as `guarddog npm scan s3://...` does.
@jailed
def test_it_scans_an_s3_object_on_the_persons_aws_account(tmp_path, monkeypatch):
    from tests.entries.test_http_hosts_way_out import _archive

    bundle, context = _tls(tmp_path / "tls")
    server, seen = _s3(context, _archive())
    outcome, row, _gates = _s3_scan(tmp_path, monkeypatch, {
        "AWS_ACCESS_KEY_ID": AKID, "AWS_SECRET_ACCESS_KEY": "stand-in-secret"}, server,
        S3_NAMES, bundle)
    assert outcome.status == "completed", (outcome, seen)
    assert row["uri"] == f"s3://{BUCKET}/{S3_KEY}" and not row["result"].get("errors"), row
    assert row["result"]["results"].get("threat-npm-preinstall-script"), row
    # It checked the account's identity, then fetched the object, each signed with its key.
    assert any(h.startswith("sts.") and signed for _m, h, _p, signed in seen), seen
    assert any(m == "GET" and S3_KEY in p and signed for m, _h, p, signed in seen), seen
    assert {h for _m, h, _p, _s in seen} <= set(S3_NAMES), seen


# A bucket in another region than its account's (no AWS_REGION): S3 redirects boto3 there
# (PermanentRedirect, x-amz-bucket-region), and its way out lets it reach the bucket's hosts in
# that region, by the account's pattern for this run alone (LaunchPlan.host_patterns), each
# connection recorded with it, as boto3 follows the redirect without Haskap.
@jailed
def test_it_follows_s3s_redirect_to_the_buckets_region(tmp_path, monkeypatch):
    from harness.entries import way_out
    from tests.entries.test_http_hosts_way_out import _archive

    names = (*S3_NAMES, *REGIONAL)
    bundle, context = _tls(tmp_path / "tls", names)
    server, seen = _s3(context, _archive(), region=REGION)
    outcome, row, _gates = _s3_scan(tmp_path, monkeypatch, {
        "AWS_ACCESS_KEY_ID": AKID, "AWS_SECRET_ACCESS_KEY": "stand-in-secret"}, server,
        names, bundle)
    assert outcome.status == "completed", (outcome, seen)
    assert row["uri"] == f"s3://{BUCKET}/{S3_KEY}" and not row["result"].get("errors"), row
    assert row["result"]["results"].get("threat-npm-preinstall-script"), row
    # Redirected from its account's region's host, then fetched from the bucket's region.
    assert any(h == f"{BUCKET}.s3.amazonaws.com" for _m, h, _p, _s in seen), seen
    assert any(m == "GET" and h == REGIONAL[0] and S3_KEY in p and signed
               for m, h, p, signed in seen), seen
    rows = way_out.rows(tmp_path / "run")
    assert any(r["target"] == f"{REGIONAL[0]}:443" and r["allowed"]
               and r.get("pattern") == f"{BUCKET}.s3.*.amazonaws.com" for r in rows), rows


# An S3-compatible server the person's AWS account names (AWS_ENDPOINT_URL: MinIO, here a
# stand-in on this computer over plain HTTP): boto3 reaches it for STS and the object,
# path-style, as the account's own service host (network.account_ports); no AWS host at all.
@jailed
def test_it_scans_an_object_on_an_s3_compatible_server(tmp_path, monkeypatch):
    from tests.entries.test_http_hosts_way_out import _archive

    server, seen = _s3(None, _archive())
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    outcome, row, gates = _s3_scan(tmp_path, monkeypatch, {
        "AWS_ACCESS_KEY_ID": AKID, "AWS_SECRET_ACCESS_KEY": "stand-in-secret",
        # (Its region under boto3's own variable too, as the account gives it: Field.also.)
        "AWS_ENDPOINT_URL": endpoint, "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1"}, server, (), None)
    assert outcome.status == "completed", (outcome, seen)
    assert row["uri"] == f"s3://{BUCKET}/{S3_KEY}" and not row["result"].get("errors"), row
    assert row["result"]["results"].get("threat-npm-preinstall-script"), row
    assert any(m == "GET" and p.startswith(f"/{BUCKET}/{S3_KEY}") and signed
               for m, _h, p, signed in seen), seen
    assert all(h.startswith("127.0.0.1") for _m, h, _p, _s in seen), seen
    assert not any("amazonaws.com" in r for g in gates for r in g.reached()), \
        [g.reached() for g in gates]


# Its S3 plans: the bucket's regional hosts by the account's pattern; with an S3-compatible
# server, no AWS host or pattern; run.py giving a bucket's pattern only on the AWS account.
def test_its_s3_plans_regions_and_endpoints(monkeypatch):
    from types import SimpleNamespace

    from harness.entries import accounts, way_out
    from harness.entries import run as entry_run

    remote = [{"ecosystem": "pypi", "name": "s3://my-bucket/x.whl", "version": None},
              {"ecosystem": "npm", "name": "s3://my.dotted.bucket/y.tgz", "version": None}]
    assert mod.s3_patterns(remote) == ("my-bucket.s3.*.amazonaws.com", "s3.*.amazonaws.com")
    assert not any("amazonaws" in h for h in mod.remote_hosts(remote, endpoint=True))
    assert way_out.covers("*.s3.*.amazonaws.com", "my-bucket.s3.*.amazonaws.com")
    assert not way_out.covers("*.s3.*.amazonaws.com", "*.s3.*.example.com")
    assert not way_out.covers("*.s3.*.amazonaws.com", "a.b.s3.*.amazonaws.com")
    e = registry.entries()["guarddog"]
    plan = SimpleNamespace(host_patterns=mod.s3_patterns(remote))
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    with pytest.raises(entry_run.EntryRefused):
        entry_run._account_patterns(e.manifest, None, plan)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "AWS_ACCESS_KEY_ID": AKID, "AWS_SECRET_ACCESS_KEY": "s"})
    assert entry_run._account_patterns(e.manifest, None, plan)[0] == plan.host_patterns
    assert e.manifest.network.account_ports == {"AWS_ENDPOINT_URL": (443,)}
    region = next(f for f in accounts.ACCOUNTS["aws"].fields if f.env == "AWS_REGION")
    assert region.also == ("AWS_DEFAULT_REGION",)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "AWS_ACCESS_KEY_ID": AKID, "AWS_SECRET_ACCESS_KEY": "s",
        "AWS_ENDPOINT_URL": "https://abc.r2.cloudflarestorage.com"})
    assert entry_run.account_services(e.manifest) == {"abc.r2.cloudflarestorage.com": (443,)}
