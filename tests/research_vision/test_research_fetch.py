# tests/research_vision/test_research_fetch.py
# Purpose: Checks that the research fetcher reaches public addresses only, follows and
#   re-checks every redirect itself, connects to the address it vetted, caps size and
#   time, and reads only the content types it can.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The suite runs as a local-only process with a loopback-only socket guard
# (tests/conftest.py). Tests of the public-address rule pass local_only=False
# and stage a public address in front of the loopback stand-in
# (tests/support/research_standin.py); nothing leaves the machine.

from __future__ import annotations

import hashlib
import io
import socket
import time

import pytest

from harness.providers.search import fetch as F
from harness.providers.search.fetch import FetchFailed, FetchRefused, Limits, fetch
from tests.support import research_standin as W
from tests.support.product import USER_AGENT


# Module-scoped fixture: the research stand-in web server; shut down after the module.
@pytest.fixture(scope="module")
def web():
    srv = W.start()
    yield srv
    srv.shutdown()
    srv.server_close()


# Function-scoped fixture: makes docs.example resolve to a public address that the
# stand-in answers for.
# Returns: The names looked up and the addresses connected to.
@pytest.fixture
def public(web, monkeypatch):
    looked = W.resolve(monkeypatch, {"docs.example": [W.PUBLIC]})
    asked = W.route_to(monkeypatch, web, W.PUBLIC)
    web.seen.clear()
    return {"looked": looked, "asked": asked}


# Makes every socket connect raise AssertionError after recording the address.
# Returns: The list of attempted addresses.
def _no_connection(monkeypatch) -> list:
    asked: list = []

    # Records address and refuses the connection.
    def connect(self, address):
        asked.append(address)
        raise AssertionError(f"a connection to {address!r} was attempted")

    monkeypatch.setattr(socket.socket, "connect", connect)
    return asked


# ------------------------------------------------------------------ addresses

# Private, loopback, metadata, link-local, CGNAT, multicast, unspecified, reserved and
# embedded IPv4 forms are refused with their kind named.
@pytest.mark.parametrize("address,kind", [
    ("10.0.0.5", "private"), ("192.168.1.10", "private"), ("172.16.0.1", "private"),
    ("127.0.0.1", "loopback"), ("::1", "loopback"),
    ("169.254.169.254", "cloud metadata"), ("fd00:ec2::254", "cloud metadata"),
    ("169.254.10.10", "link-local"), ("fe80::1", "link-local"),
    ("100.64.0.1", "CGNAT"), ("224.0.0.1", "multicast"), ("ff02::1", "multicast"),
    ("0.0.0.0", "unspecified"), ("::", "unspecified"), ("240.0.0.1", "reserved"),
    ("::ffff:10.0.0.5", "IPv4-mapped form of 10.0.0.5"),
    ("::ffff:169.254.169.254", "IPv4-mapped form of 169.254.169.254"),
    ("::ffff:127.0.0.1", "IPv4-mapped"), ("::10.0.0.5", "IPv4-compatible"),
    ("2002:a00:5::", "6to4 form of 10.0.0.5"), ("64:ff9b::a00:5", "NAT64 form of 10.0.0.5"),
    ("fc00::1", "private"),
])
def test_addresses_that_are_not_public_are_refused_and_named(address, kind):
    assert kind in F.address_refusal(address)


# Public IPv4 and IPv6 addresses, including mapped and NAT64 forms of public IPv4, are
# permitted.
@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700::1111",
                                     "::ffff:8.8.8.8", "64:ff9b::808:808"])
def test_public_addresses_are_permitted(address):
    assert F.address_refusal(address) == ""


# A name that resolves to a private or metadata address is refused, naming it, before
# any connection.
@pytest.mark.parametrize("address", ["10.0.0.5", "169.254.169.254"])
def test_a_name_resolving_to_a_private_address_is_refused_before_connecting(
        monkeypatch, address):
    W.resolve(monkeypatch, {"intranet.example": [address]})
    asked = _no_connection(monkeypatch)
    with pytest.raises(FetchRefused, match="only public addresses") as err:
        fetch("http://intranet.example/admin", local_only=False)
    assert address in err.value.reason
    assert asked == []


# IPv4-mapped IPv6 forms of private and metadata addresses are refused, by name or
# literal, before any connection.
def test_an_ipv4_mapped_ipv6_private_address_is_refused(monkeypatch):
    W.resolve(monkeypatch, {"mapped.example": ["::ffff:10.0.0.5"]})
    asked = _no_connection(monkeypatch)
    with pytest.raises(FetchRefused, match="IPv4-mapped form of 10.0.0.5"):
        fetch("http://mapped.example/", local_only=False)
    with pytest.raises(FetchRefused, match="IPv4-mapped form of 169.254.169.254"):
        fetch("http://[::ffff:169.254.169.254]/latest/meta-data/", local_only=False)
    assert asked == []


# A name with both a public and a private address is refused whole.
def test_one_private_address_among_public_ones_refuses_the_name(monkeypatch):
    W.resolve(monkeypatch, {"split.example": [W.PUBLIC, "10.0.0.5"]})
    _no_connection(monkeypatch)
    with pytest.raises(FetchRefused, match="10.0.0.5"):
        fetch("http://split.example/", local_only=False)


# Outside a local-only process a loopback address is refused.
def test_a_loopback_address_is_refused_outside_a_local_only_process(web):
    with pytest.raises(FetchRefused, match="loopback"):
        fetch(web.base + "/plain", local_only=False)


# ------------------------------------------------------------------ the URL

# Schemes other than http and https, and a URL without a scheme, are refused without a
# connection.
@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://docs.example/x",
                                 "gopher://docs.example/", "javascript:alert(1)",
                                 "docs.example/no-scheme"])
def test_only_http_and_https_are_fetched(monkeypatch, url):
    asked = _no_connection(monkeypatch)
    with pytest.raises(FetchRefused, match="only http and https"):
        fetch(url, local_only=False)
    assert asked == []


# Malformed URLs are refused.
@pytest.mark.parametrize("url", ["http://[::1", "http://docs.example:port/", "http:///x"])
def test_a_url_that_cannot_be_read_is_refused(monkeypatch, url):
    _no_connection(monkeypatch)
    with pytest.raises(FetchRefused):
        fetch(url, local_only=False)


# A URL with a user name or password is refused.
def test_a_url_carrying_credentials_is_refused(web):
    with pytest.raises(FetchRefused, match="user name or password"):
        fetch(f"http://user:secret@127.0.0.1:{web.port}/plain")


# ------------------------------------------------------------------ redirects

# A redirect to a name with a private address is refused and nothing is sent there.
def test_a_redirect_to_a_private_address_is_refused(web, public, monkeypatch):
    W.resolve(monkeypatch, {"docs.example": [W.PUBLIC], "internal.example": ["10.0.0.5"]})
    with pytest.raises(FetchRefused) as err:
        fetch("http://docs.example/redirect?to=http://internal.example/secret",
              local_only=False)
    assert "a redirect to http://internal.example/secret was refused" in err.value.reason
    assert "private" in err.value.reason
    assert public["asked"] == [W.PUBLIC]          # nothing was sent to 10.0.0.5
    assert web.paths() == ["/redirect?to=http://internal.example/secret"]


# A redirect to the cloud metadata address is refused.
def test_a_redirect_to_the_metadata_address_is_refused(web, public):
    with pytest.raises(FetchRefused, match="cloud metadata"):
        fetch("http://docs.example/redirect?to=http://169.254.169.254/latest/meta-data/",
              local_only=False)
    assert public["asked"] == [W.PUBLIC]


# A redirect to a file: URL is refused.
def test_a_redirect_to_another_scheme_is_refused(web):
    with pytest.raises(FetchRefused, match="redirect to file:///etc/passwd was refused"):
        fetch(web.base + "/redirect?to=file:///etc/passwd")


# Five redirects are followed to the end; a sixth is refused.
def test_five_redirects_are_followed_and_a_sixth_is_refused(web):
    web.seen.clear()
    result = fetch(web.base + "/chain/5")
    assert result.text == "end of the chain"
    assert len(result.redirects) == 5 and result.final_url == web.base + "/chain/0"
    web.seen.clear()
    with pytest.raises(FetchRefused, match="redirected more than 5 times"):
        fetch(web.base + "/chain/6")
    assert web.paths() == [f"/chain/{n}" for n in range(6, 0, -1)]


# No request sends a cookie or Authorization back, and each carries the research
# User-Agent.
def test_no_cookie_or_credential_is_ever_sent(web):
    web.seen.clear()
    fetch(web.base + "/redirect?to=/page")
    fetch(web.base + "/page")
    assert len(web.seen) == 3
    for request in web.seen:
        names = {k.lower() for k in request["headers"]}
        assert "cookie" not in names and "authorization" not in names
        assert request["headers"]["User-Agent"] == f"{USER_AGENT} (research fetch)"


# ------------------------------------------------------------------ rebinding

# Against DNS rebinding the fetch resolves once, connects to the vetted address, and
# still sends the host name in Host.
def test_the_connection_goes_to_the_vetted_address_not_a_second_answer(web, monkeypatch):
    looked = W.resolve(monkeypatch, {"docs.example": [W.PUBLIC]},
                       later={"docs.example": ["10.0.0.5"]})
    asked = W.route_to(monkeypatch, web, W.PUBLIC)
    web.seen.clear()
    result = fetch("http://docs.example/plain", local_only=False)
    assert result.address == W.PUBLIC and asked == [W.PUBLIC]
    assert looked == ["docs.example"]
    assert web.seen[0]["headers"]["Host"] == "docs.example"
    assert result.text.startswith("plain words")


# When the first vetted address does not answer, the next vetted one is tried.
def test_a_second_vetted_address_is_tried_when_the_first_does_not_answer(web, monkeypatch):
    W.resolve(monkeypatch, {"docs.example": ["2606:4700::1111", W.PUBLIC]})
    asked = W.route_to(monkeypatch, web, W.PUBLIC)
    result = fetch("http://docs.example/plain", local_only=False)
    assert asked == ["2606:4700::1111", W.PUBLIC] and result.address == W.PUBLIC


# TLS on the vetted address is checked for the host name, with SNI and Host naming it.
def test_tls_is_checked_for_the_host_name_on_the_vetted_address(web, monkeypatch, tmp_path):
    server_tls, client_tls = W.certificate(tmp_path, "docs.example")
    secure = W.start(server_tls)
    try:
        W.resolve(monkeypatch, {"docs.example": [W.PUBLIC]})
        asked = W.route_to(monkeypatch, secure, W.PUBLIC)
        result = fetch("https://docs.example/plain", local_only=False, tls=client_tls)
        assert asked == [W.PUBLIC] and result.address == W.PUBLIC
        assert secure.sni == ["docs.example"]
        assert secure.seen[0]["headers"]["Host"] == "docs.example"
    finally:
        secure.shutdown()
        secure.server_close()


# A certificate for another name fails the fetch before any request is sent.
def test_a_certificate_for_another_name_is_refused(monkeypatch, tmp_path):
    server_tls, _ = W.certificate(tmp_path, "other.example")
    _, client_tls = W.certificate(tmp_path, "docs.example")
    secure = W.start(server_tls)
    try:
        W.resolve(monkeypatch, {"docs.example": [W.PUBLIC]})
        W.route_to(monkeypatch, secure, W.PUBLIC)
        with pytest.raises(FetchFailed, match="TLS with docs.example failed"):
            fetch("https://docs.example/plain", local_only=False, tls=client_tls)
        assert secure.seen == []
    finally:
        secure.shutdown()
        secure.server_close()


# ------------------------------------------------------------------ local-only

# A local-only process reaches loopback stand-ins by address and by localhost.
def test_a_local_only_process_reaches_loopback_stand_ins(web):
    assert fetch(web.base + "/plain").text.startswith("plain words")
    assert fetch(f"http://localhost:{web.port}/json").text == '{"answer": 42}'


# A local-only process refuses every other URL without even a DNS lookup.
def test_a_local_only_process_refuses_everything_else_unresolved(monkeypatch):
    looked = W.resolve(monkeypatch, {"docs.example": ["127.0.0.1"]})
    for url in ("http://docs.example/", "https://93.184.216.34/", "http://10.0.0.5/"):
        with pytest.raises(FetchRefused, match="only reaches local stand-ins"):
            fetch(url)
    assert looked == []          # not even a DNS question was asked


# local_only=True applies without the environment variable.
def test_local_only_can_be_asked_for_explicitly(monkeypatch, web):
    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    assert fetch(web.base + "/plain", local_only=True).status == 200
    with pytest.raises(FetchRefused, match="only reaches local stand-ins"):
        fetch("http://docs.example/", local_only=True)


# ------------------------------------------------------------------ limits

# A body over the size cap is truncated at it, hashed as received, and the gap is named.
def test_the_size_cap_truncates_and_says_so(web):
    result = fetch(web.base + "/big")
    assert result.truncated and result.byte_count == F.MAX_BYTES
    assert result.sha256 == hashlib.sha256(b"a" * F.MAX_BYTES).hexdigest()
    assert any("2000000-byte limit" in g for g in result.gaps)
    small = fetch(web.base + "/plain", limits=Limits(max_bytes=5))
    assert small.truncated and small.text == "plain"


# A body exactly at the cap is not marked truncated.
def test_a_body_exactly_at_the_cap_is_not_truncated(web):
    exact = fetch(web.base + "/json", limits=Limits(max_bytes=len(b'{"answer": 42}')))
    assert not exact.truncated and exact.text == '{"answer": 42}'


# The total time limit ends a slow body with a failure within seconds.
def test_the_total_time_limit_ends_a_slow_body(web):
    started = time.monotonic()
    with pytest.raises(FetchFailed, match="time limit"):
        fetch(web.base + "/slow", limits=Limits(total_seconds=0.6))
    assert time.monotonic() - started < 3


# ------------------------------------------------------------------ content

# HTML is read with its title and text, without script, style, noscript, template or
# JSON-LD content.
def test_html_is_read_without_scripts_styles_or_noscript(web):
    result = fetch(web.base + "/page")
    assert result.title == "Haskap install notes"
    assert result.content_type == "text/html"
    for hidden in ("SCRIPT-TEXT", "color: red", "NOSCRIPT-TEXT", "TEMPLATE-TEXT",
                   "LDJSON-TEXT"):
        assert hidden not in result.text
    assert "Install" in result.text
    assert "Run make setup first." in result.text
    assert "- one\n- two" in result.text
    assert "def f():\n    return 1" in result.text


# Paragraphs, table rows and preformatted text keep their line structure.
def test_html_paragraphs_rows_and_preformatted_text_keep_their_shape():
    text, title = F._html(b"<title>T</title><p>a</p><p>b</p><table><tr><td>1</td>"
                          b"<td>2</td></tr><tr><td>3</td></tr></table>"
                          b"<pre>  indented\n    more</pre>", None, False, [])
    assert title == "T"
    assert text == "a\n\nb\n\n1 2\n3\n\n  indented\n    more"


# The result records the requested and final URL, status, address, size, digest and UTC
# time, and its record holds no text.
def test_the_result_records_what_was_fetched(web):
    result = fetch(web.base + "/page#install")
    assert result.requested_url == web.base + "/page#install"
    assert result.final_url == web.base + "/page#install"
    assert result.status == 200 and result.address == "127.0.0.1"
    assert result.byte_count == len(W.PAGE)
    assert result.sha256 == hashlib.sha256(W.PAGE).hexdigest()
    assert result.fetched_at.endswith("+00:00")
    assert "text" not in result.record() and result.record()["sha256"] == result.sha256


# Plain text, JSON and PDF bodies are read.
def test_plain_text_json_and_pdf_are_read(web):
    assert fetch(web.base + "/plain").text == "plain words, and a café\n"
    assert fetch(web.base + "/json").content_type == "application/json"
    doc = fetch(web.base + "/pdf")
    assert "Hello research PDF" in doc.text and doc.title == "Standin PDF"


# A PDF carrying more pages than the cap, even within the byte cap, is read only to the
# cap and the rest named in a gap, so parsing an untrusted PDF is bounded.
def test_a_pdf_with_more_pages_than_the_cap_is_bounded():
    from pypdf import PdfReader, PdfWriter

    one = PdfReader(io.BytesIO(W.pdf("PAGEMARK", "Many pages")))
    writer = PdfWriter()
    for _ in range(F.MAX_PDF_PAGES + 10):
        writer.add_page(one.pages[0])
    buf = io.BytesIO()
    writer.write(buf)
    gaps: list[str] = []
    text, _title = F._pdf(buf.getvalue(), None, False, gaps)
    assert text.count("PAGEMARK") == F.MAX_PDF_PAGES
    assert any("only the first" in g for g in gaps), gaps


# A gzip body sent without being asked for is decoded.
def test_a_compressed_body_is_decoded_even_though_it_was_not_asked_for(web):
    assert fetch(web.base + "/gzip").text == "compressed anyway"


# Images and bodies without a content type are refused, naming the type.
@pytest.mark.parametrize("path,named", [("/image", "image/png"),
                                         ("/untyped", "no content type")])
def test_other_content_types_are_refused_with_the_type(web, path, named):
    with pytest.raises(FetchRefused, match=named):
        fetch(web.base + path)


# A host that refuses connections fails the fetch with "could not be reached".
def test_an_unreachable_host_fails_rather_than_hangs(monkeypatch):
    W.resolve(monkeypatch, {"down.example": [W.PUBLIC]})

    # Refuses every connection.
    def refuse(self, address):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    with pytest.raises(FetchFailed, match="could not be reached"):
        fetch("http://down.example/", local_only=False)
