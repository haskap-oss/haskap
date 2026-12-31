// harness/platform/shared/native/src/entries/key_sign.rs
// Purpose: Requests that a client signs with its key, signed again with the real one: AWS Signature Version 4 (a
//   request, an aws-chunked body, a presigned URL), Tencent Cloud's TC3, Azure Storage's SharedKey and JSON Web Tokens.
//   Only what the jail itself signed with its placeholder is signed again, over the host it is sent to. The Python module
//   tells of each form.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/key_sign.py.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::LazyLock;

use pyo3::exceptions::{PyIndexError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use regex::bytes::Regex as Bytes;

use crate::data::{Any, is};
use crate::disk::normal;
use crate::py::{loads, words};
use crate::pyre::{Re, lower, strip};
use crate::urls::{last, pairs, quote, unquote, unquote_plus};

const STREAMING: &str = "STREAMING-AWS4-HMAC-SHA256-PAYLOAD";
const EMPTY_SHA: &str = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

type Fields = Vec<(String, String)>;

fn re(pattern: &str) -> Re {
    Re::new(pattern, "")
}

const SIGV4_PATTERN: &str = r"AWS4-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*Signature=([0-9a-f]{64})";
static SIGV4: LazyLock<Re> = LazyLock::new(|| re(SIGV4_PATTERN));
static TC3: LazyLock<Re> = LazyLock::new(|| {
    re(
        r"TC3-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*Signature=([0-9a-f]{64})",
    )
});

// The credential-scope services whose requests make credentials of their own (a session token, an access key, a role's or
// a federated user's keys): never signed again here, whatever the account (the jail would be given keys that no
// placeholder stands for).
const MINTING_SIGV4: [&str; 7] = [
    "sts",
    "iam",
    "sso",
    "sso-oidc",
    "sso-oauth",
    "cognito-identity",
    "signin",
];
const MINTING_TC3: [&str; 2] = ["sts", "cam"];

fn sha256(py: Python<'_>, data: &[u8]) -> PyResult<String> {
    let made = py
        .import("hashlib")?
        .call_method1("sha256", (PyBytes::new(py, data),))?;
    made.call_method0("hexdigest")?.extract()
}

fn hmac<'py>(py: Python<'py>, key: &[u8], text: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let of = (PyBytes::new(py, key), PyBytes::new(py, text), "sha256");
    Ok(py.import("hmac")?.call_method1("digest", of)?.cast_into()?)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

// Returns: Whether ``a`` and ``b`` are the same, in a time that does not tell where they differ.
fn same<'py>(
    py: Python<'py>,
    a: impl IntoPyObject<'py>,
    b: impl IntoPyObject<'py>,
) -> PyResult<bool> {
    py.import("hmac")?
        .call_method1("compare_digest", (a, b))?
        .extract()
}

// Returns: The value of the first of ``headers`` named ``name`` (in lower case), else "".
fn field<'a>(headers: &'a Fields, name: &str) -> &'a str {
    let found = headers.iter().find(|(k, _)| lower(k) == name);
    found.map_or("", |(_, v)| v)
}

fn at(scope: &[String], n: usize) -> PyResult<&str> {
    let part = scope.get(n).map(String::as_str);
    part.ok_or_else(|| PyIndexError::new_err("list index out of range"))
}

// Returns: Whether a request signed for credential-scope service ``service`` over headers ``signed`` of ``headers`` may be
//   signed again on a connection to ``host``: not a service that makes credentials (``minting``), and its own host header
//   signed and naming ``host`` itself (not another the signature would be good for).
fn is_scoped(
    minting: &[&str],
    service: &str,
    signed: &[&str],
    headers: &Fields,
    host: &str,
) -> bool {
    if minting.contains(&lower(service).as_str()) || !signed.contains(&"host") {
        return false;
    }
    let given = lower(strip(field(headers, "host")));
    let named = given
        .rsplit_once(':')
        .filter(|(_, port)| !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()));
    let given = named
        .map_or(given.as_str(), |(name, _)| name)
        .trim_end_matches('.');
    !host.is_empty() && given == lower(host).trim_end_matches('.')
}

// Returns: The canonical query of ``query`` (each name and value encoded as SigV4 and TC3 do, sorted).
fn canonical_query(query: &str) -> String {
    let encoded = |t: &str| quote(t.as_bytes(), "-_.~");
    let mut all: Vec<_> = pairs(query)
        .iter()
        .map(|(k, v)| (encoded(k), encoded(v)))
        .collect();
    all.sort();
    let all: Vec<_> = all.iter().map(|(k, v)| format!("{k}={v}")).collect();
    all.join("&")
}

// Returns: The headers ``signed`` names, one a line, each value's spaces made one (and, for TC3, in lower case).
fn canonical_headers(headers: &Fields, signed: &[&str], lowered: bool) -> String {
    let mut out = String::new();
    for name in signed {
        let of = headers.iter().filter(|(k, _)| lower(k) == *name);
        let values: Vec<String> = of
            .map(|(_, v)| words(v).collect::<Vec<_>>().join(" "))
            .collect();
        let value = values.join(",");
        let value = if lowered { lower(&value) } else { value };
        out.push_str(&format!("{name}:{value}\n"));
    }
    out
}

// Returns: SigV4's signing key of ``secret`` for credential scope ``scope``.
#[pyfunction]
fn sigv4_key<'py>(
    py: Python<'py>,
    secret: &str,
    scope: Vec<String>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mut key = hmac(
        py,
        format!("AWS4{secret}").as_bytes(),
        at(&scope, 1)?.as_bytes(),
    )?;
    for part in [at(&scope, 2)?, at(&scope, 3)?, "aws4_request"] {
        key = hmac(py, key.as_bytes(), part.as_bytes())?;
    }
    Ok(key)
}

// A request as it is signed.
#[derive(Clone, Copy)]
struct Request<'a> {
    method: &'a str,
    target: &'a str,
    headers: &'a Fields,
    body: &'a [u8],
}

// How a SigV4 signature is made beyond its request: when (else its x-amz-date), over what payload hash (else as its fields
// or its body have it), and whether it stands in a URL.
#[derive(Clone, Copy, Default)]
struct Sigv4<'a> {
    when: &'a str,
    payload: &'a str,
    presigned: bool,
}

// Returns: The SigV4 signature of ``request`` with secret ``secret`` (the canonical request as AWS documents it: its path
//   encoded again for every service but S3, its query sorted, its signed headers as listed, its payload hash).
fn sigv4_of(
    py: Python<'_>,
    secret: &str,
    scope: &[String],
    signed: &[&str],
    request: Request<'_>,
    how: Sigv4<'_>,
) -> PyResult<String> {
    let (path, query) = request
        .target
        .split_once('?')
        .unwrap_or((request.target, ""));
    let mut query = query.to_owned();
    if how.presigned {
        // A presigned URL's own signature is not part of what it signs.
        let own = |p: &&str| unquote_plus(p.split('=').next().unwrap_or("")) != "X-Amz-Signature";
        query = query.split('&').filter(own).collect::<Vec<_>>().join("&");
    }
    let uri = if at(scope, 3)? == "s3" {
        if path.is_empty() { "/" } else { path }.to_owned()
    } else if path.is_empty() || path == "/" {
        "/".to_owned()
    } else {
        let mut plain = normal(unquote(path).as_bytes());
        if path.ends_with('/') && plain != b"/" {
            plain.push(b'/');
        }
        quote(quote(&plain, "/~").as_bytes(), "/~")
    };
    let or = |given: &str, name: &str| match given {
        "" => field(request.headers, name).to_owned(),
        _ => given.to_owned(),
    };
    let mut payload = or(how.payload, "x-amz-content-sha256");
    if payload.is_empty() {
        payload = sha256(py, request.body)?;
    }
    let canonical = [
        request.method,
        &uri,
        &canonical_query(&query),
        &canonical_headers(request.headers, signed, false),
        &signed.join(";"),
        &payload,
    ]
    .join("\n");
    let to_sign = [
        "AWS4-HMAC-SHA256",
        &or(how.when, "x-amz-date"),
        &scope[1..].join("/"),
        &sha256(py, canonical.as_bytes())?,
    ]
    .join("\n");
    let key = sigv4_key(py, secret, scope.to_vec())?;
    Ok(hex(hmac(py, key.as_bytes(), to_sign.as_bytes())?.as_bytes()))
}

#[pyfunction]
#[pyo3(signature = (secret, scope, signed, method, target, headers, body, *, when="", payload="", presigned=false))]
#[allow(clippy::too_many_arguments)]
fn sigv4_signature(
    py: Python<'_>,
    secret: &str,
    scope: Vec<String>,
    signed: Vec<String>,
    method: &str,
    target: &str,
    headers: &Any<'_>,
    body: &[u8],
    when: &str,
    payload: &str,
    presigned: bool,
) -> PyResult<String> {
    let request = Request {
        method,
        target,
        headers: &fields(headers)?,
        body,
    };
    let signed: Vec<&str> = signed.iter().map(String::as_str).collect();
    let how = Sigv4 {
        when,
        payload,
        presigned,
    };
    sigv4_of(py, secret, &scope, &signed, request, how)
}

// Returns: The TC3 signature of ``request`` with secret ``secret``; ``digest``: its body's hash, when that is known.
fn tc3_of(
    py: Python<'_>,
    secret: &str,
    scope: &[String],
    signed: &[&str],
    request: Request<'_>,
    digest: &str,
) -> PyResult<String> {
    let (path, query) = request
        .target
        .split_once('?')
        .unwrap_or((request.target, ""));
    let service = at(scope, 2)?;
    let digest = match digest {
        "" => sha256(py, request.body)?,
        _ => digest.to_owned(),
    };
    let canonical = [
        request.method,
        if path.is_empty() { "/" } else { path },
        query,
        &canonical_headers(request.headers, signed, true),
        &signed.join(";"),
        &digest,
    ]
    .join("\n");
    let to_sign = [
        "TC3-HMAC-SHA256",
        field(request.headers, "x-tc-timestamp"),
        &scope[1..].join("/"),
        &sha256(py, canonical.as_bytes())?,
    ]
    .join("\n");
    let mut key = hmac(
        py,
        format!("TC3{secret}").as_bytes(),
        at(scope, 1)?.as_bytes(),
    )?;
    for part in [service, "tc3_request"] {
        key = hmac(py, key.as_bytes(), part.as_bytes())?;
    }
    Ok(hex(hmac(py, key.as_bytes(), to_sign.as_bytes())?.as_bytes()))
}

#[pyfunction]
#[pyo3(signature = (secret, scope, signed, method, target, headers, body, digest=""))]
#[allow(clippy::too_many_arguments)]
fn tc3_signature(
    py: Python<'_>,
    secret: &str,
    scope: Vec<String>,
    signed: Vec<String>,
    method: &str,
    target: &str,
    headers: &Any<'_>,
    body: &[u8],
    digest: &str,
) -> PyResult<String> {
    let request = Request {
        method,
        target,
        headers: &fields(headers)?,
        body,
    };
    let signed: Vec<&str> = signed.iter().map(String::as_str).collect();
    tc3_of(py, secret, &scope, &signed, request, digest)
}

// Returns: ``headers`` (a list of names and values). Errors: Python's own, for what is none.
fn fields(headers: &Any<'_>) -> PyResult<Fields> {
    headers.try_iter()?.map(|pair| pair?.extract()).collect()
}

// Returns: The signature of one aws-chunked chunk whose data hashes to ``digest``, or, with ``kind`` "TRAILER", of the
//   trailing headers that do.
#[pyfunction]
fn chunk_signature(
    py: Python<'_>,
    kind: &str,
    key: &[u8],
    place: (String, String),
    before: &str,
    digest: &str,
) -> PyResult<String> {
    let (when, scope) = place;
    let empty = if kind == "PAYLOAD" {
        format!("{EMPTY_SHA}\n")
    } else {
        String::new()
    };
    let text = format!("AWS4-HMAC-SHA256-{kind}\n{when}\n{scope}\n{before}\n{empty}{digest}");
    Ok(hex(hmac(py, key, text.as_bytes())?.as_bytes()))
}

// Returns: (its size's hex digits, where its data starts) of the chunk head at the start of ``body``; None when none is
//   there.
fn chunk_head(body: &[u8]) -> Option<(&[u8], usize)> {
    const BEFORE: &[u8] = b";chunk-signature=";
    let n = body.iter().take_while(|b| b.is_ascii_hexdigit()).count();
    let rest = body[n..].strip_prefix(BEFORE)?;
    let (signature, rest) = rest.split_at_checked(64)?;
    let is_hex = signature
        .iter()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
    (n > 0 && is_hex && rest.starts_with(b"\r\n")).then(|| (&body[..n], n + BEFORE.len() + 66))
}

// Returns: An aws-chunked body with each chunk's signature (and the trailer's) made again with ``secret``, chained from the
//   request's own signature ``seed`` as AWS documents it; None when it is not such a body.
#[pyfunction]
fn aws_chunked<'py>(
    py: Python<'py>,
    body: &[u8],
    secret: &str,
    scope: Vec<String>,
    when: &str,
    seed: &str,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let key = sigv4_key(py, secret, scope.clone())?;
    let place = (when.to_owned(), scope[1..].join("/"));
    let (mut out, mut rest, mut before) = (Vec::new(), body, seed.to_owned());
    loop {
        let Some((digits, start)) = chunk_head(rest) else {
            return Ok(None);
        };
        // (A size no memory holds is one its body is short of.)
        let size = std::str::from_utf8(digits).map(|d| usize::from_str_radix(d, 16));
        let Ok(Ok(size)) = size else {
            return Ok(None);
        };
        let Some((data, after)) = rest[start..].split_at_checked(size) else {
            return Ok(None);
        };
        let digest = sha256(py, data)?;
        before = chunk_signature(
            py,
            "PAYLOAD",
            key.as_bytes(),
            place.clone(),
            &before,
            &digest,
        )?;
        out.extend(
            [
                digits,
                b";chunk-signature=",
                before.as_bytes(),
                b"\r\n",
                data,
            ]
            .concat(),
        );
        rest = after;
        if size == 0 {
            break;
        }
        let Some(after) = rest.strip_prefix(b"\r\n") else {
            return Ok(None);
        };
        out.extend(b"\r\n");
        rest = after;
    }
    out.extend(trailed(py, rest, key.as_bytes(), place, &before)?);
    Ok(Some(PyBytes::new(py, &out)))
}

// Returns: ``text`` without the spaces around it, as Python strips bytes.
fn stripped(mut text: &[u8]) -> &[u8] {
    let is_space = |b: &u8| matches!(b, b' ' | b'\t'..=b'\r');
    while text.first().is_some_and(is_space) {
        text = &text[1..];
    }
    while text.last().is_some_and(is_space) {
        text = &text[..text.len() - 1];
    }
    text
}

// Returns: ``text`` in pieces between line ends (CRLF).
fn crlf_lines(text: &[u8]) -> Vec<&[u8]> {
    let mut out = Vec::new();
    let mut from = 0;
    for at in memchr::memmem::find_iter(text, b"\r\n") {
        out.push(&text[from..at]);
        from = at + 2;
    }
    out.push(&text[from..]);
    out
}

// Returns: What follows an aws-chunked body's last chunk (``rest``: its trailing headers, a checksum, and their signature,
//   or the closing CRLF alone) with the trailer's signature made again, chained from the last chunk's ``before``.
fn trailed(
    py: Python<'_>,
    rest: &[u8],
    key: &[u8],
    place: (String, String),
    before: &str,
) -> PyResult<Vec<u8>> {
    const NAME: &[u8] = b"x-amz-trailer-signature:";
    if rest.starts_with(b"\r\n") && memchr::memmem::find(rest, NAME).is_none() {
        return Ok(rest.into());
    }
    let is_own = |line: &[u8]| {
        let start = line.get(..NAME.len());
        start.is_some_and(|s| s.eq_ignore_ascii_case(NAME))
    };
    let lines = crlf_lines(rest);
    let mut canonical = Vec::new();
    for line in &lines {
        if let Some(colon) = memchr::memchr(b':', line)
            && !is_own(line)
        {
            canonical.extend(stripped(&line[..colon]).to_ascii_lowercase());
            canonical.push(b':');
            canonical.extend(stripped(&line[colon + 1..]));
            canonical.push(b'\n');
        }
    }
    let digest = sha256(py, &canonical)?;
    let signature = chunk_signature(py, "TRAILER", key, place, before, &digest)?;
    let signature = [NAME, signature.as_bytes()].concat();
    let signed = lines
        .into_iter()
        .map(|line| if is_own(line) { &signature } else { line });
    Ok(signed.collect::<Vec<_>>().join(&b"\r\n"[..]))
}

#[pyfunction]
fn trailer<'py>(
    py: Python<'py>,
    rest: &[u8],
    key: &[u8],
    place: (String, String),
    before: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(py, &trailed(py, rest, key, place, before)?))
}

// A key whose requests are signed again (harness.entries.intercept.Swap): its account, the placeholder the jail has and
// the real one.
struct Swap<'py> {
    it: Any<'py>,
}

impl<'py> Swap<'py> {
    fn all(swaps: &Any<'py>) -> PyResult<Vec<Self>> {
        swaps.try_iter()?.map(|it| Ok(Swap { it: it? })).collect()
    }

    fn signs(&self, form: &str) -> PyResult<bool> {
        Ok(is(&self.it.getattr("service")?.getattr("sign")?, form))
    }

    fn is_kind(&self, kind: &str) -> PyResult<bool> {
        Ok(is(&self.it.getattr("kind")?, kind))
    }

    fn text(&self, name: &str) -> PyResult<String> {
        self.it.getattr(name)?.extract()
    }

    // Notes in ``used`` that its signature was made.
    fn note(&self, used: &Any<'py>) -> PyResult<()> {
        used.call_method1("append", ((self.it.getattr("account")?, "signature"),))?;
        Ok(())
    }
}

// A request the jail sent, and as it goes on with its placeholders replaced.
struct Passed<'a> {
    before: Request<'a>,
    after: Request<'a>,
    // Its body's SHA-256 when it is not in memory, "" otherwise.
    digest: &'a str,
    // The host the connection is to.
    host: &'a str,
}

// Returns: Authorization value ``value`` with its SigV4 or TC3 signature made again with the real secret of ``swap`` (and
//   where the signature stands), when the jail made it with the placeholder; else None.
fn authorization(
    py: Python<'_>,
    form: &str,
    value: &str,
    swap: &Swap<'_>,
    passed: &Passed<'_>,
) -> PyResult<Option<(String, String)>> {
    let is_aws = form == "sigv4";
    let Some(found) = if is_aws { &SIGV4 } else { &TC3 }.search(value) else {
        return Ok(None);
    };
    let scope: Vec<String> = found.text(1).split('/').map(str::to_owned).collect();
    let (parts, end, minting) = match is_aws {
        true => (5, "aws4_request", &MINTING_SIGV4[..]),
        false => (4, "tc3_request", &MINTING_TC3[..]),
    };
    if scope.len() != parts || scope[parts - 1] != end {
        return Ok(None);
    }
    let signed: Vec<&str> = found.text(2).split(';').collect();
    let service = &scope[parts - 2];
    if !is_scoped(
        minting,
        service,
        &signed,
        passed.before.headers,
        passed.host,
    ) {
        return Ok(None);
    }
    // (A digest given stands for the body only where its fields declare no payload hash.)
    let declared = is_aws && !field(passed.after.headers, "x-amz-content-sha256").is_empty();
    let payload = if declared { "" } else { passed.digest };
    let sign = |secret: &str, request| {
        if is_aws {
            let how = Sigv4 {
                payload,
                ..Sigv4::default()
            };
            sigv4_of(py, secret, &scope, &signed, request, how)
        } else {
            tc3_of(py, secret, &scope, &signed, request, payload)
        }
    };
    if !same(
        py,
        sign(&swap.text("placeholder")?, passed.before)?,
        found.text(3),
    )? {
        return Ok(None);
    }
    let real = sign(&swap.text("value")?, passed.after)?;
    let (start, end) = found.group(3).unwrap_or_default();
    Ok(Some((
        format!("{}{real}{}", &value[..start], &value[end..]),
        real,
    )))
}

// Returns: (headers, body) of a request signed again: harness.entries.key_sign.resign tells how.
#[pyfunction]
#[pyo3(signature = (swaps, method, target, target_after, before, after, body_before, body_after, used, digest="", *, host))]
#[allow(clippy::too_many_arguments)]
fn resign<'py>(
    py: Python<'py>,
    swaps: &Any<'py>,
    method: &str,
    target: &str,
    target_after: &str,
    before: &Any<'py>,
    after: &Any<'py>,
    body_before: &[u8],
    body_after: Bound<'py, PyBytes>,
    used: &Any<'py>,
    digest: &str,
    host: &str,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyBytes>)> {
    let all = Swap::all(swaps)?;
    let (was, mut now) = (fields(before)?, fields(after)?);
    let sent = now.clone();
    let passed = Passed {
        before: Request {
            method,
            target,
            headers: &was,
            body: body_before,
        },
        after: Request {
            method,
            target: target_after,
            headers: &sent,
            body: body_after.as_bytes(),
        },
        digest,
        host,
    };
    let mut body = body_after.clone();
    for (name, value) in &mut now {
        if lower(name) != "authorization" {
            continue;
        }
        if value.starts_with("AWS4-HMAC-SHA256") {
            for swap in &all {
                if !swap.signs("sigv4")? {
                    continue;
                }
                let Some((got, seed)) = authorization(py, "sigv4", value, swap, &passed)? else {
                    continue;
                };
                *value = got;
                swap.note(used)?;
                if field(&sent, "x-amz-content-sha256").starts_with(STREAMING)
                    && !body_after.as_bytes().is_empty()
                {
                    // Its body's chunks, each signed in a chain from this signature.
                    let scope = SIGV4.search(value).map(|found| found.text(1).to_owned());
                    let scope = scope.unwrap_or_default();
                    let scope = scope.split('/').map(str::to_owned).collect();
                    let secret = swap.text("value")?;
                    let when = field(&sent, "x-amz-date");
                    let chunks =
                        aws_chunked(py, body_after.as_bytes(), &secret, scope, when, &seed)?;
                    if let Some(chunks) = chunks {
                        body = chunks;
                    }
                }
                break;
            }
        } else if value.starts_with("TC3-HMAC-SHA256") {
            for swap in &all {
                if swap.signs("tc3")?
                    && let Some((got, _)) = authorization(py, "tc3", value, swap, &passed)?
                {
                    *value = got;
                    swap.note(used)?;
                    break;
                }
            }
        } else if value.starts_with("SharedKey ") {
            for swap in &all {
                if swap.signs("sharedkey")?
                    && let Some(got) = sharedkey(py, value, swap, &passed)?
                {
                    *value = got;
                    swap.note(used)?;
                    break;
                }
            }
        } else if let Some(token) = after_word(value, "bearer ").map(strip)
            && is_token(token)
        {
            let token = PyString::new(py, token);
            if let Some(got) = token_again(&token, &all, used)? {
                let start: String = value.chars().take(7).collect();
                *value = start + &got;
            }
        } else if after_word(value, "nostr ").is_some() {
            let url = format!("https://{host}{target}");
            let of = (value.as_str(), swaps, used, url, method);
            let nostr = py.import("harness.entries.key_nostr")?;
            *value = nostr.call_method1("header", of)?.extract()?;
        }
    }
    let mut length = None;
    let mut is_nostr = false;
    for swap in &all {
        is_nostr |= swap.is_kind("nostr")?;
    }
    if is_nostr && memchr::memmem::find(body.as_bytes(), b"\"pubkey\"").is_some() {
        // A Nostr event (or a list holding events) in a JSON body: signed again.
        let nostr = py.import("harness.entries.key_nostr")?;
        let got = nostr.call_method1("body", (&body, swaps, used))?;
        let got = got.cast_into::<PyBytes>()?;
        if got.as_bytes() != body.as_bytes() {
            length = Some(got.as_bytes().len());
            body = got;
        }
    }
    if memchr::memmem::find(body.as_bytes(), b"assertion").is_some() {
        let kind = field(&now, "content-type").to_owned();
        let got = with_assertion(py, body.as_bytes(), &kind, &all, used)?;
        body = PyBytes::new(py, &got);
        if got != body_after.as_bytes() {
            length = Some(got.len());
        }
    }
    if let Some(length) = length {
        for (name, value) in &mut now {
            if lower(name) == "content-length" {
                *value = length.to_string();
            }
        }
    }
    // (A header left as it was is the one that was given.)
    let out = PyList::empty(py);
    for ((given, was), is) in after.try_iter()?.zip(&sent).zip(&now) {
        out.append(if was == is {
            given?
        } else {
            is.into_pyobject(py)?.into_any()
        })?;
    }
    Ok((out, body))
}

// Returns: What follows ``word`` (its case does not count) at the start of ``value``; None when it does not start so.
fn after_word<'a>(value: &'a str, word: &str) -> Option<&'a str> {
    let end = value
        .char_indices()
        .nth(word.len())
        .map_or(value.len(), |(n, _)| n);
    (lower(&value[..end]) == word).then(|| &value[end..])
}

// Returns: Whether ``text`` is written as a JSON Web Token.
fn is_token(text: &str) -> bool {
    let parts: Vec<&str> = text.split('.').collect();
    let is_plain = |b: u8| b.is_ascii_alphanumeric() || b == b'_' || b == b'-';
    parts.len() == 3
        && !parts[0].is_empty()
        && !parts[1].is_empty()
        && parts.iter().all(|part| part.bytes().all(is_plain))
}

// Returns: ``got`` unless it failed for a value that is none (a ValueError, a TypeError), then None.
fn valid<T>(py: Python<'_>, got: PyResult<T>) -> PyResult<Option<T>> {
    match got {
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            Ok(None)
        }
        got => got.map(Some),
    }
}

// Returns: The SharedKey string-to-sign of a request to Azure Storage in each way a client may make it, always in the same
//   order: harness.entries.key_sign tells them.
#[pyfunction]
fn sharedkey_strings(
    method: &str,
    target: &str,
    headers: &Any<'_>,
    account: &str,
) -> PyResult<Vec<String>> {
    Ok(strings_to_sign(method, target, &fields(headers)?, account))
}

fn strings_to_sign(method: &str, target: &str, headers: &Fields, account: &str) -> Vec<String> {
    const REST: [&str; 9] = [
        "content-length",
        "content-md5",
        "content-type",
        "date",
        "if-modified-since",
        "if-match",
        "if-none-match",
        "if-unmodified-since",
        "range",
    ];
    let of = |name: &str| match (name, field(headers, name)) {
        ("content-length", "0") => "",
        (_, value) => value,
    };
    let (encoding, language) = (of("content-encoding"), of("content-language"));
    let named = headers
        .iter()
        .map(|(k, _)| lower(k))
        .filter(|k| k.starts_with("x-ms-"));
    let plain: BTreeSet<String> = named.collect();
    let plain: Vec<&String> = plain.iter().collect();
    let mut hyphens_last = plain.clone();
    hyphens_last.sort_by_key(|name| (name.replace('-', ""), name.as_str()));
    let (path, query) = target.split_once('?').unwrap_or((target, ""));
    let mut whole: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for (name, value) in pairs(query) {
        whole.entry(lower(&name)).or_default().push(value);
    }
    let mut single: BTreeMap<String, String> = BTreeMap::new();
    for part in query.split('&') {
        if let Some((name, value)) = part.split_once('=')
            && !name.is_empty()
            && !value.is_empty()
            && !value.contains('=')
        {
            single.insert(lower(name), unquote(value).into_owned());
        }
    }
    let start = format!("/{account}{}", if path.is_empty() { "/" } else { path });
    let mut every = start.clone();
    for (name, values) in &mut whole {
        values.sort();
        every.push_str(&format!("\n{name}:{}", values.join(",")));
    }
    let mut only = start;
    for (name, value) in &single {
        only.push_str(&format!("\n{name}:{value}"));
    }
    let method = method.to_uppercase();
    let rest = REST.map(of).join("\n");
    let mut out = Vec::new();
    for (one, two) in [(encoding, language), (language, encoding)] {
        for order in [&plain, &hyphens_last] {
            let mut canonical = String::new();
            for name in order {
                canonical.push_str(&format!("{name}:{}\n", strip(field(headers, name))));
            }
            for resource in [&every, &only] {
                out.push(format!(
                    "{method}\n{one}\n{two}\n{rest}\n{canonical}{resource}"
                ));
            }
        }
    }
    out
}

// Returns: Azure Storage SharedKey value ``value`` ("SharedKey account:signature") made again with the real account key of
//   ``swap`` (base64) when the jail made it with the placeholder; else None.
fn sharedkey(
    py: Python<'_>,
    value: &str,
    swap: &Swap<'_>,
    passed: &Passed<'_>,
) -> PyResult<Option<String>> {
    let said = strip(value.strip_prefix("SharedKey ").unwrap_or_default());
    let Some((account, signature)) = said.split_once(':').filter(|(name, _)| !name.is_empty())
    else {
        return Ok(None);
    };
    let base64 = py.import("base64")?;
    let how = PyDict::new(py);
    how.set_item("validate", true)?;
    let decoded = |text: String| -> PyResult<Vec<u8>> {
        base64
            .call_method("b64decode", (text,), Some(&how))?
            .extract()
    };
    let keys = || -> PyResult<_> {
        let mine = decoded(swap.text("placeholder")?)?;
        let real = decoded(swap.text("value")?)?;
        Ok((mine, real, decoded(signature.to_owned())?))
    };
    let Some((mine, real, given)) = valid(py, keys())? else {
        return Ok(None);
    };
    let strings = |r: &Request<'_>| strings_to_sign(r.method, r.target, r.headers, account);
    for (n, text) in strings(&passed.before).iter().enumerate() {
        if same(
            py,
            hmac(py, &mine, text.as_bytes())?,
            PyBytes::new(py, &given),
        )? {
            // (The same form of string-to-sign, over the request as it goes on.)
            let again = &strings(&passed.after)[n];
            let made = hmac(py, &real, again.as_bytes())?;
            let made = base64.call_method1("b64encode", (made,))?;
            let made: String = made.call_method1("decode", ("ascii",))?.extract()?;
            return Ok(Some(format!("SharedKey {account}:{made}")));
        }
    }
    Ok(None)
}

// Returns: ``token`` signed again with the real key of the swap whose placeholder signed it (its header and claims as the
//   jail made them); None when none did.
fn token_again<'py>(
    token: &Bound<'py, PyString>,
    swaps: &[Swap<'py>],
    used: &Any<'py>,
) -> PyResult<Option<String>> {
    let py = token.py();
    let base64 = py.import("base64")?;
    let decoded = |text: &Any<'py>| -> PyResult<Any<'py>> {
        let pad = "=".repeat(text.len()?.wrapping_neg() % 4);
        base64.call_method1("urlsafe_b64decode", (text.add(pad)?,))
    };
    let read = || -> PyResult<_> {
        let parts = token.call_method1("split", (".",))?;
        let [head, claims, signature]: [Any<'py>; 3] = parts.extract()?;
        let known = loads(&decoded(&head)?)?;
        let signature = decoded(&signature)?;
        Ok((head, claims, known, signature))
    };
    let Some((head, claims, known, signature)) = valid(py, read())? else {
        return Ok(None);
    };
    let form = crate::data::text(&known.call_method1("get", ("alg",))?)?;
    let signing = head.add(".")?.add(claims)?;
    let bytes = signing
        .call_method1("encode", ("ascii",))?
        .cast_into::<PyBytes>()?;
    let signing: String = signing.extract()?;
    for swap in swaps {
        let real = if form.is("HS256") && swap.is_kind("text")? && swap.signs("jwt")? {
            let made = |key: String| hmac(py, key.as_bytes(), bytes.as_bytes());
            if !same(py, made(swap.text("placeholder")?)?, &signature)? {
                continue;
            }
            made(swap.text("value")?)?.into_any()
        } else if ["RS256", "PS256", "ES256"].iter().any(|f| form.is(f)) && swap.is_kind("pem")? {
            let keys = py.import("harness.entries.key_sign")?;
            let of = (swap.it.getattr("placeholder")?, &form, &bytes, &signature);
            if !keys.call_method1("_verify", of)?.is_truthy()? {
                continue;
            }
            keys.call_method1("_sign", (swap.it.getattr("value")?, &form, &bytes))?
        } else {
            continue;
        };
        swap.note(used)?;
        let made = base64.call_method1("urlsafe_b64encode", (real,))?;
        let made: String = made.call_method1("decode", ("ascii",))?.extract()?;
        return Ok(Some(format!("{signing}.{}", made.trim_end_matches('='))));
    }
    Ok(None)
}

// The fields of a token request that hold a token the client signed with its key.
const ASSERTIONS: [&str; 2] = ["assertion", "client_assertion"];

// Returns: ``body`` (a form, or JSON as ``kind`` says) with its assertions signed again with the real key.
fn with_assertion<'py>(
    py: Python<'py>,
    body: &[u8],
    kind: &str,
    swaps: &[Swap<'py>],
    used: &Any<'py>,
) -> PyResult<Vec<u8>> {
    if lower(kind).contains("json") {
        let read = match loads(PyBytes::new(py, body).as_any()) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(body.into()),
            read => read?,
        };
        let mut body = body.to_vec();
        if let Some(held) = crate::data::as_dict(&read) {
            for name in ASSERTIONS {
                if let Some(token) = held.get_item(name)?
                    && let Ok(token) = token.cast::<PyString>()
                    && let Some(got) = token_again(token, swaps, used)?
                {
                    body = replaced(&body, token.extract::<String>()?.as_bytes(), got.as_bytes());
                }
            }
        }
        return Ok(body);
    }
    let latin = |text: &[u8]| -> String { text.iter().map(|b| char::from(*b)).collect() };
    let mut out: Vec<Vec<u8>> = Vec::new();
    for pair in body.split(|b| *b == b'&') {
        let mut made = pair.to_vec();
        if let Some(equals) = memchr::memchr(b'=', pair)
            && ASSERTIONS.contains(&unquote_plus(&latin(&pair[..equals])).as_str())
        {
            let token = PyString::new(py, &unquote_plus(&latin(&pair[equals + 1..])));
            if let Some(got) = token_again(&token, swaps, used)? {
                made = [&pair[..=equals], got.as_bytes()].concat();
            }
        }
        out.push(made);
    }
    Ok(out.join(&b'&'))
}

fn replaced(text: &[u8], what: &[u8], with: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    let mut from = 0;
    for at in memchr::memmem::find_iter(text, what) {
        out.extend(&text[from..at]);
        out.extend(with);
        from = at + what.len();
    }
    out.extend(&text[from..]);
    out
}

fn is_signature(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

// Returns: ``target_after`` with a SigV4 presigned URL's X-Amz-Signature made again: harness.entries.key_sign.presigned.
#[pyfunction]
#[pyo3(signature = (swaps, method, target, target_after, before, after, body, used, digest="", *, host))]
#[allow(clippy::too_many_arguments)]
fn presigned<'py>(
    py: Python<'py>,
    swaps: &Any<'py>,
    method: &str,
    target: &str,
    target_after: &str,
    before: &Any<'py>,
    after: &Any<'py>,
    body: &[u8],
    used: &Any<'py>,
    digest: &str,
    host: &str,
) -> PyResult<String> {
    let as_it_was = Ok(target_after.to_owned());
    if !target.contains("X-Amz-Signature=") || !target.contains("X-Amz-Credential=") {
        return as_it_was;
    }
    let query = pairs(target.split_once('?').map_or("", |(_, query)| query));
    let said = |name: &str| last(&query, name).unwrap_or("");
    if said("X-Amz-Algorithm") != "AWS4-HMAC-SHA256" {
        return as_it_was;
    }
    let scope: Vec<String> = said("X-Amz-Credential")
        .split('/')
        .map(str::to_owned)
        .collect();
    let signed = last(&query, "X-Amz-SignedHeaders").unwrap_or("host");
    let signed: Vec<&str> = signed.split(';').collect();
    let (signature, when) = (said("X-Amz-Signature"), said("X-Amz-Date"));
    if scope.len() != 5 || scope[4] != "aws4_request" || !is_signature(signature) {
        return as_it_was;
    }
    let (was, now) = (fields(before)?, fields(after)?);
    if !is_scoped(&MINTING_SIGV4, &scope[3], &signed, &was, host) {
        return as_it_was;
    }
    let of_body = match digest {
        "" => sha256(py, body)?,
        _ => digest.to_owned(),
    };
    for swap in Swap::all(swaps)? {
        if !swap.signs("sigv4")? {
            continue;
        }
        for payload in ["UNSIGNED-PAYLOAD", &of_body] {
            let how = Sigv4 {
                when,
                payload,
                presigned: true,
            };
            let request = Request {
                method,
                target,
                headers: &was,
                body,
            };
            let mine = sigv4_of(
                py,
                &swap.text("placeholder")?,
                &scope,
                &signed,
                request,
                how,
            )?;
            if !same(py, mine, signature)? {
                continue;
            }
            let request = Request {
                method,
                target: target_after,
                headers: &now,
                body,
            };
            let real = sigv4_of(py, &swap.text("value")?, &scope, &signed, request, how)?;
            swap.note(used)?;
            return Ok(with_signature(target_after, &real));
        }
    }
    as_it_was
}

// Returns: ``target`` with each X-Amz-Signature in it now ``signature``.
fn with_signature(target: &str, signature: &str) -> String {
    const NAME: &str = "X-Amz-Signature=";
    let mut out = String::with_capacity(target.len());
    let mut rest = target;
    while let Some(at) = rest.find(NAME) {
        let (before, after) = rest.split_at(at + NAME.len());
        out.push_str(before);
        rest = after;
        if rest.get(..64).is_some_and(is_signature) {
            out.push_str(signature);
            rest = &rest[64..];
        }
    }
    out + rest
}

// A SigV4 presigned URL in a file (its query up to its signature, and what follows it), plain or with its "&" written
// "&amp;" (HTML).
static PRESIGNED_URL: LazyLock<Option<Bytes>> = LazyLock::new(|| {
    Bytes::new(
        r#"(?-u)https://([A-Za-z0-9.-]+(?::[0-9]{1,5})?)(/[^\s\x0b"'<>\\`?]*\?[^\s\x0b"'<>\\`]*?X-Amz-Signature=)([0-9a-f]{64})((?:&(?:amp;)?[A-Za-z0-9._~%-]+=[A-Za-z0-9._~%-]*)*)"#,
    )
    .ok()
});
// The methods a presigned URL handed on may have been signed for.
const URL_METHODS: [&str; 5] = ["GET", "HEAD", "PUT", "POST", "DELETE"];
// The most headers beyond its host a presigned URL handed on may be signed over, and the most ways of reading their
// values tried, for it to be signed again.
const URL_HEADERS: usize = 6;
const URL_TRIES: usize = 64;

// Returns: The values ``data`` gives header ``name`` (as a JSON member, a curl -H, a YAML or HTTP field, a form field:
//   "name": "value", name: value, name=value), each also cut at its first comma, in order, at most 8: what a URL signed
//   over that header is sent with, as what the run wrote says (only the one the jail signed checks out).
fn header_values(data: &[u8], name: &str) -> Vec<String> {
    let name: String = name.bytes().map(|b| format!(r"\x{b:02x}")).collect();
    let pattern =
        format!(r#"(?i-u){name}["']?[\s\x0b]*[:=][\s\x0b]*["']?([^"'\r\n<>{{}}]{{0,512}})"#);
    let Ok(pattern) = Bytes::new(&pattern) else {
        return Vec::new();
    };
    let mut out: Vec<String> = Vec::new();
    let mut at = 0;
    while out.len() < 8
        && at <= data.len()
        && let Some(found) = pattern.captures_at(data, at)
        && let (Some(whole), Some(value)) = (found.get(0), found.get(1))
    {
        let before = whole.start().checked_sub(1).and_then(|n| data.get(n));
        if before.is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'-') {
            at = whole.start() + 1;
            continue;
        }
        at = whole.end();
        let value = String::from_utf8_lossy(value.as_bytes());
        let value = strip(strip(&value).trim_end_matches([',', ';']));
        for one in [value, strip(value.split(',').next().unwrap_or(""))] {
            if !out.iter().any(|had| had == one) {
                out.push(one.to_owned());
            }
        }
    }
    out.truncate(8);
    out
}

// Returns: Every way of taking one of each of ``values`` in turn, the last changing first, at most ``most``.
fn ways(values: &[Vec<String>], most: usize) -> Vec<Vec<&str>> {
    let mut out: Vec<Vec<&str>> = vec![Vec::new()];
    for of in values {
        out = out
            .iter()
            .flat_map(|had| of.iter().map(|v| [&had[..], &[v.as_str()]].concat()))
            .take(most)
            .collect();
    }
    out
}

// A presigned URL found in a file, read.
struct Url<'py> {
    host: String,
    target: String,
    scope: Vec<String>,
    signed: Vec<String>,
    when: String,
    // The Unix time it is good until.
    until: Any<'py>,
}

// Returns: The presigned URL of ``host`` with ``target``; None for one that is not signed again (not SigV4, for a service
//   that makes credentials, over too many headers, or expired at ``now``).
fn url_of<'py>(host: &str, target: String, now: &Any<'py>) -> PyResult<Option<Url<'py>>> {
    let py = now.py();
    let query = pairs(target.split_once('?').map_or("", |(_, query)| query));
    let said = |name: &str| last(&query, name).unwrap_or("").to_owned();
    let parts = |name: &str, by: char| said(name).split(by).map(str::to_owned).collect::<Vec<_>>();
    let scope = parts("X-Amz-Credential", '/');
    let signed = parts("X-Amz-SignedHeaders", ';');
    if said("X-Amz-Algorithm") != "AWS4-HMAC-SHA256"
        || scope.len() != 5
        || scope[4] != "aws4_request"
        || !signed.iter().any(|name| name == "host")
        || signed.iter().filter(|name| *name != "host").count() > URL_HEADERS
        || MINTING_SIGV4.contains(&lower(&scope[3]).as_str())
    {
        return Ok(None);
    }
    let when = said("X-Amz-Date");
    let read = || -> PyResult<Any<'py>> {
        let date = py
            .import("time")?
            .call_method1("strptime", (&when, "%Y%m%dT%H%M%SZ"))?;
        let start = py.import("calendar")?.call_method1("timegm", (date,))?;
        start.add(
            py.get_type::<pyo3::types::PyInt>()
                .call1((said("X-Amz-Expires"),))?,
        )
    };
    let until = match read() {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) =>
        {
            return Ok(None);
        }
        until => until?,
    };
    if until.le(now)? {
        return Ok(None);
    }
    Ok(Some(Url {
        host: host.to_ascii_lowercase(),
        target,
        scope,
        signed,
        when,
        until,
    }))
}

// Returns: (``data`` with each presigned URL the jail signed signed again, what was signed):
//   harness.entries.key_sign.resign_urls tells which.
#[pyfunction]
#[pyo3(signature = (data, swaps, now, on_host, left=None))]
fn resign_urls<'py>(
    data: Bound<'py, PyBytes>,
    swaps: &Any<'py>,
    now: &Any<'py>,
    on_host: &Any<'py>,
    left: Option<Bound<'py, PyList>>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyList>)> {
    let py = data.py();
    let done = PyList::empty(py);
    let held = data.as_bytes();
    let signed_at = py.detach(|| memchr::memmem::find(held, b"X-Amz-Signature=").is_some());
    let Some(pattern) = PRESIGNED_URL.as_ref().filter(|_| signed_at) else {
        return Ok((data, done));
    };
    let mut aws = Vec::new();
    for swap in Swap::all(swaps)? {
        if swap.signs("sigv4")? {
            aws.push(swap);
        }
    }
    let mut out = Vec::new();
    let mut from = 0;
    for found in pattern.captures_iter(held) {
        let (Some(host), Some(start), Some(signature), Some(rest)) =
            (found.get(1), found.get(2), found.get(3), found.get(4))
        else {
            continue;
        };
        let plain = |part: &[u8]| -> PyResult<String> {
            let part = replaced(part, b"&amp;", b"&");
            PyBytes::new(py, &part)
                .call_method1("decode", ("ascii",))?
                .extract()
        };
        let given = plain(host.as_bytes())?;
        let signature_text = plain(signature.as_bytes())?;
        // (What is written "&amp;" may end a part and begin the next: the whole is read.)
        let target = plain(&held[start.start()..rest.end()])?;
        let Some(url) = url_of(&given, target, now)? else {
            continue;
        };
        if let Some(real) = url_again(
            held,
            &url,
            &given,
            &signature_text,
            &aws,
            on_host,
            &left,
            &done,
        )? {
            out.extend(&held[from..signature.start()]);
            out.extend(real.as_bytes());
            from = signature.end();
        }
    }
    if from == 0 {
        return Ok((data, done));
    }
    out.extend(&held[from..]);
    Ok((PyBytes::new(py, &out), done))
}

// Returns: The real signature of ``url`` (its host as ``given``) that the jail signed as ``signature``, noted in ``done``;
//   None when it is left as it is, noted in ``left`` when ``data`` does not give the values of headers it is signed over.
#[allow(clippy::too_many_arguments)]
fn url_again<'py>(
    data: &[u8],
    url: &Url<'py>,
    given: &str,
    signature: &str,
    swaps: &[Swap<'py>],
    on_host: &Any<'py>,
    left: &Option<Bound<'py, PyList>>,
    done: &Bound<'py, PyList>,
) -> PyResult<Option<String>> {
    let py = on_host.py();
    let others: Vec<&str> = url
        .signed
        .iter()
        .map(String::as_str)
        .filter(|n| *n != "host")
        .collect();
    // The values of the headers beyond its host, as what the run wrote gives them.
    let values: Vec<Vec<String>> = others
        .iter()
        .map(|name| header_values(data, name))
        .collect();
    let missing: Vec<&str> = others
        .iter()
        .zip(&values)
        .filter_map(|(name, of)| of.is_empty().then_some(*name))
        .collect();
    let is_on = |swap: &Swap<'py>| on_host.call1((&url.host, &swap.it))?.is_truthy();
    if !missing.is_empty() {
        let Some(left) = left else {
            return Ok(None);
        };
        for swap in swaps {
            if !is_on(swap)? {
                continue;
            }
            let settings = swap.it.getattr("settings")?;
            if !settings.is_truthy()? {
                continue;
            }
            let mut held = settings.call_method0("values")?.try_iter()?;
            if held.any(|v| v.is_ok_and(|v| is(&v, &url.scope[0]))) {
                let of = (swap.it.getattr("account")?, &url.host, missing, &url.until);
                let of = of.into_pyobject(py)?;
                if !left.contains(&of)? {
                    left.append(of)?;
                }
                break;
            }
        }
        return Ok(None);
    }
    let tries = ways(&values, URL_TRIES);
    let signed: Vec<&str> = url.signed.iter().map(String::as_str).collect();
    for swap in swaps {
        if !is_on(swap)? {
            continue;
        }
        let (mine, real) = (swap.text("placeholder")?, swap.text("value")?);
        for method in URL_METHODS {
            for payload in ["UNSIGNED-PAYLOAD", EMPTY_SHA] {
                for one in &tries {
                    let mut headers: Fields = vec![("host".to_owned(), given.to_owned())];
                    let more = others.iter().zip(one);
                    headers.extend(more.map(|(k, v)| ((*k).to_owned(), (*v).to_owned())));
                    let request = Request {
                        method,
                        target: &url.target,
                        headers: &headers,
                        body: b"",
                    };
                    let how = Sigv4 {
                        when: &url.when,
                        payload,
                        presigned: true,
                    };
                    let sign = |key: &str| sigv4_of(py, key, &url.scope, &signed, request, how);
                    if !same(py, sign(&mine)?, signature)? {
                        continue;
                    }
                    let path = url.target.split('?').next().unwrap_or("");
                    let account = swap.it.getattr("account")?;
                    done.append((account, &url.host, method, path, &url.until))?;
                    return Ok(Some(sign(&real)?));
                }
            }
        }
    }
    Ok(None)
}

// What harness/entries/key_sign.py calls.
#[pymodule(name = "key_sign")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::{
        aws_chunked, chunk_signature, presigned, resign, resign_urls, sharedkey_strings, sigv4_key,
        sigv4_signature, tc3_signature, trailer,
    };

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add("SIGV4_PATTERN", SIGV4_PATTERN)?;
        m.add("STREAMING", STREAMING)?;
        let minting = PyDict::new(m.py());
        let of = |all: &[&str]| pyo3::types::PyFrozenSet::new(m.py(), all);
        minting.set_item("sigv4", of(&MINTING_SIGV4)?)?;
        minting.set_item("tc3", of(&MINTING_TC3)?)?;
        m.add("MINTING", minting)
    }
}
