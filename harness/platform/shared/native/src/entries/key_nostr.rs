// harness/platform/shared/native/src/entries/key_nostr.rs
// Purpose: A Nostr private key kept off a machine: BIP-340 signatures on secp256k1, a key's encodings (hex, NIP-19 nsec),
//   and Nostr events that a jail signed with its placeholder key signed again with the real one, where the Python
//   module says which are.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/key_nostr.py; .../src/entries/key_sign.rs.

use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};

use crate::data::{Any, Dict, as_dict, below, call, is};
use crate::py::{Text, loads, str_of};
use crate::pyre::{lower, strip};

// A number below 2^256, its lowest 64 bits first.
type Num = [u64; 4];

// The field secp256k1 is over, 2^256 - 2^32 - 977, and how many points its generator makes.
const P: Num = [0xFFFF_FFFE_FFFF_FC2F, u64::MAX, u64::MAX, u64::MAX];
const N: Num = [
    0xBFD2_5E8C_D036_4141,
    0xBAAE_DCE6_AF48_A03B,
    0xFFFF_FFFF_FFFF_FFFE,
    u64::MAX,
];
const G: (Num, Num) = (
    [
        0x59F2_815B_16F8_1798,
        0x029B_FCDB_2DCE_28D9,
        0x55A0_6295_CE87_0B07,
        0x79BE_667E_F9DC_BBAC,
    ],
    [
        0x9C47_D08F_FB10_D4B8,
        0xFD17_B448_A685_5419,
        0x5DA4_FBFC_0E11_08A8,
        0x483A_DA77_26A3_C465,
    ],
);
const ZERO: Num = [0; 4];
const ONE: Num = [1, 0, 0, 0];

fn number(bytes: &[u8; 32]) -> Num {
    let mut out = ZERO;
    for (n, word) in bytes.as_chunks::<8>().0.iter().enumerate() {
        out[3 - n] = u64::from_be_bytes(*word);
    }
    out
}

fn bytes_of(n: &Num) -> [u8; 32] {
    let mut out = [0; 32];
    for (at, word) in out.as_chunks_mut::<8>().0.iter_mut().enumerate() {
        *word = n[3 - at].to_be_bytes();
    }
    out
}

fn is_less(a: &Num, b: &Num) -> bool {
    a.iter().rev().lt(b.iter().rev())
}

fn is_odd(a: &Num) -> bool {
    a[0] & 1 == 1
}

// Returns: (``a`` + ``b``, whether it went past 2^256).
fn plus(a: &Num, b: &Num) -> (Num, bool) {
    let (mut out, mut carry) = (ZERO, false);
    for n in 0..4 {
        let (one, first) = a[n].overflowing_add(b[n]);
        let (one, second) = one.overflowing_add(u64::from(carry));
        (out[n], carry) = (one, first || second);
    }
    (out, carry)
}

// Returns: ``a`` - ``b``, past 0 from 2^256 down.
fn less(a: &Num, b: &Num) -> Num {
    let (mut out, mut borrow) = (ZERO, false);
    for n in 0..4 {
        let (one, first) = a[n].overflowing_sub(b[n]);
        let (one, second) = one.overflowing_sub(u64::from(borrow));
        (out[n], borrow) = (one, first || second);
    }
    out
}

// Returns: ``a`` + ``b`` below ``m``, both below it.
fn add(a: &Num, b: &Num, m: &Num) -> Num {
    let (sum, past) = plus(a, b);
    if past || !is_less(&sum, m) {
        less(&sum, m)
    } else {
        sum
    }
}

fn sub(a: &Num, b: &Num, m: &Num) -> Num {
    let out = less(a, b);
    if is_less(a, b) { plus(&out, m).0 } else { out }
}

// Returns: ``a`` times ``b``, its lowest 64 bits first.
fn product(a: &Num, b: &Num) -> [u64; 8] {
    let mut out = [0_u64; 8];
    for (i, x) in a.iter().enumerate() {
        let mut carry = 0_u128;
        for (j, y) in b.iter().enumerate() {
            let sum = u128::from(*x) * u128::from(*y) + u128::from(out[i + j]) + carry;
            out[i + j] = sum as u64;
            carry = sum >> 64;
        }
        out[i + 4] = carry as u64;
    }
    out
}

// Returns: ``a`` times ``b`` below P: what is past 2^256 counts 2^32 + 977 times.
fn mul(a: &Num, b: &Num) -> Num {
    const OVER: u128 = (1 << 32) + 977;
    let all = product(a, b);
    let (mut out, mut carry) = (ZERO, 0_u128);
    for n in 0..4 {
        let sum = u128::from(all[n]) + u128::from(all[n + 4]) * OVER + carry;
        out[n] = sum as u64;
        carry = sum >> 64;
    }
    while carry > 0 {
        let mut more = carry * OVER;
        for word in &mut out {
            more += u128::from(*word);
            *word = more as u64;
            more >>= 64;
        }
        carry = more;
    }
    if is_less(&out, &P) {
        out
    } else {
        less(&out, &P)
    }
}

// Returns: ``a`` times ``b`` below N (seldom needed: a bit at a time).
fn mul_n(a: &Num, b: &Num) -> Num {
    let mut out = ZERO;
    for word in product(a, b).iter().rev() {
        for bit in (0..64).rev() {
            out = add(&out, &out, &N);
            if word >> bit & 1 == 1 {
                out = add(&out, &ONE, &N);
            }
        }
    }
    out
}

// Returns: ``a`` to the power ``to`` below P.
fn power(a: &Num, to: &Num) -> Num {
    let mut out = ONE;
    for word in to.iter().rev() {
        for bit in (0..64).rev() {
            out = mul(&out, &out);
            if word >> bit & 1 == 1 {
                out = mul(&out, a);
            }
        }
    }
    out
}

// A point of the curve in Jacobian coordinates; None: the point at infinity.
type Point = Option<(Num, Num, Num)>;

fn doubled(a: Point) -> Point {
    let (x, y, z) = a.filter(|(_, y, _)| *y != ZERO)?;
    let twice = |a: &Num| add(a, a, &P);
    let ys = mul(&y, &y);
    let s = twice(&twice(&mul(&x, &ys)));
    let xs = mul(&x, &x);
    let m = add(&twice(&xs), &xs, &P);
    let x3 = sub(&mul(&m, &m), &twice(&s), &P);
    let y4 = twice(&twice(&twice(&mul(&ys, &ys))));
    let y3 = sub(&mul(&m, &sub(&s, &x3, &P)), &y4, &P);
    Some((x3, y3, twice(&mul(&y, &z))))
}

fn joined(a: Point, b: Point) -> Point {
    let (Some((x1, y1, z1)), Some((x2, y2, z2))) = (a, b) else {
        return a.or(b);
    };
    let (z1s, z2s) = (mul(&z1, &z1), mul(&z2, &z2));
    let (u1, u2) = (mul(&x1, &z2s), mul(&x2, &z1s));
    let (s1, s2) = (mul(&mul(&y1, &z2s), &z2), mul(&mul(&y2, &z1s), &z1));
    if u1 == u2 {
        return if s1 == s2 { doubled(a) } else { None };
    }
    let (h, r) = (sub(&u2, &u1, &P), sub(&s2, &s1, &P));
    let h2 = mul(&h, &h);
    let h3 = mul(&h, &h2);
    let u1h2 = mul(&u1, &h2);
    let x3 = sub(&sub(&mul(&r, &r), &h3, &P), &add(&u1h2, &u1h2, &P), &P);
    let y3 = sub(&mul(&r, &sub(&u1h2, &x3, &P)), &mul(&s1, &h3), &P);
    Some((x3, y3, mul(&mul(&h, &z1), &z2)))
}

// Returns: ``k`` times ``point`` (as many steps whatever ``k`` is).
fn times(k: &Num, point: (Num, Num)) -> Point {
    let one = Some((point.0, point.1, ONE));
    let mut out = None;
    for word in k.iter().rev() {
        for bit in (0..64).rev() {
            out = doubled(out);
            let with = joined(out, one);
            if word >> bit & 1 == 1 {
                out = with;
            }
        }
    }
    out
}

// Returns: The x and y of ``point``; None for the one at infinity.
fn plain(point: Point) -> Option<(Num, Num)> {
    let (x, y, z) = point?;
    let inverse = power(&z, &less(&P, &[2, 0, 0, 0]));
    let squared = mul(&inverse, &inverse);
    Some((mul(&x, &squared), mul(&y, &mul(&squared, &inverse))))
}

// Returns: The point with ``x`` whose y is even; None when the curve has none.
fn lifted(x: Num) -> Option<(Num, Num)> {
    if !is_less(&x, &P) {
        return None;
    }
    let c = add(&mul(&mul(&x, &x), &x), &[7, 0, 0, 0], &P);
    // ((P + 1) / 4: P is 3 above a multiple of 4.)
    let mut root = plus(&P, &ONE).0;
    for n in 0..4 {
        root[n] = root[n] >> 2 | root.get(n + 1).map_or(0, |high| high << 62);
    }
    let y = power(&c, &root);
    if mul(&y, &y) != c {
        return None;
    }
    Some((x, if is_odd(&y) { less(&P, &y) } else { y }))
}

fn hashed(py: Python<'_>, data: &[u8]) -> PyResult<[u8; 32]> {
    let made = call(py, "hashlib", "sha256", (PyBytes::new(py, data),))?;
    made.call_method0("digest")?.extract()
}

fn tagged(py: Python<'_>, tag: &str, data: &[&[u8]]) -> PyResult<[u8; 32]> {
    let tag = hashed(py, tag.as_bytes())?;
    hashed(py, &[&tag, &tag, &data.concat()[..]].concat())
}

// Returns: The number ``bytes`` are, below N.
fn below_n(bytes: &[u8; 32]) -> Num {
    let all = number(bytes);
    if is_less(&all, &N) {
        all
    } else {
        less(&all, &N)
    }
}

// Returns: Secret ``d`` (a whole number). Errors: ValueError for one that is no secp256k1 secret.
fn secret_of(d: &Any<'_>) -> PyResult<Num> {
    let bytes = d.call_method1("to_bytes", (32, "big"));
    let bytes: Option<[u8; 32]> = match bytes {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(d.py()) => None,
        bytes => Some(bytes?.extract()?),
    };
    let d = bytes.map(|b| number(&b)).filter(is_secret);
    d.ok_or_else(|| PyValueError::new_err("a secp256k1 secret is 1..n-1"))
}

fn is_secret(d: &Num) -> bool {
    *d != ZERO && is_less(d, &N)
}

// Returns: The x-only public key of secret ``d``, and its y.
fn public_of(d: &Num) -> (Num, Num) {
    plain(times(d, G)).unwrap_or_default()
}

// Returns: The x-only public key (32 bytes) of secret ``d``.
#[pyfunction]
fn public_key<'py>(d: &Any<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let of = public_of(&secret_of(d)?);
    Ok(PyBytes::new(d.py(), &bytes_of(&of.0)))
}

// Returns: ``n`` random bytes.
fn random(py: Python<'_>, n: usize) -> PyResult<Vec<u8>> {
    call(py, "secrets", "token_bytes", (n,))?.extract()
}

// Returns: BIP-340's signature of 32-byte ``msg`` by secret ``d`` (``aux``: its 32 random bytes).
#[pyfunction]
#[pyo3(signature = (msg, d, aux=None))]
fn sign<'py>(msg: &[u8], d: &Any<'py>, aux: Option<Vec<u8>>) -> PyResult<Bound<'py, PyBytes>> {
    let msg: &[u8; 32] = msg
        .try_into()
        .map_err(|_| PyValueError::new_err("BIP-340 signs a 32-byte message here"))?;
    let signature = signed(d.py(), msg, secret_of(d)?, aux)?;
    Ok(PyBytes::new(d.py(), &signature))
}

fn signed(py: Python<'_>, msg: &[u8; 32], d: Num, aux: Option<Vec<u8>>) -> PyResult<Vec<u8>> {
    let public = public_of(&d);
    let d = if is_odd(&public.1) { less(&N, &d) } else { d };
    let key = bytes_of(&public.0);
    let aux = aux.map_or_else(|| random(py, 32), Ok)?;
    let mut hidden = bytes_of(&d);
    for (one, with) in hidden.iter_mut().zip(tagged(py, "BIP0340/aux", &[&aux])?) {
        *one ^= with;
    }
    let nonce = below_n(&tagged(py, "BIP0340/nonce", &[&hidden, &key, msg])?);
    if nonce == ZERO {
        return Err(PyValueError::new_err("BIP-340 made a zero nonce"));
    }
    let r = public_of(&nonce);
    let nonce = if is_odd(&r.1) {
        less(&N, &nonce)
    } else {
        nonce
    };
    let first = bytes_of(&r.0);
    let e = below_n(&tagged(py, "BIP0340/challenge", &[&first, &key, msg])?);
    let second = bytes_of(&add(&nonce, &mul_n(&e, &d), &N));
    Ok([first, second].concat())
}

// Returns: Whether ``sig`` is BIP-340's signature of ``msg`` by x-only public key ``public``.
#[pyfunction]
#[pyo3(signature = (msg, r#pub, sig))]
fn verify(py: Python<'_>, msg: &[u8], r#pub: &[u8], sig: &[u8]) -> PyResult<bool> {
    let (Ok(key), Some((first, second))) = (<&[u8; 32]>::try_from(r#pub), halves(sig)) else {
        return Ok(false);
    };
    let (r, s) = (number(first), number(second));
    let Some(point) = lifted(number(key)).filter(|_| is_less(&r, &P) && is_less(&s, &N)) else {
        return Ok(false);
    };
    let e = below_n(&tagged(py, "BIP0340/challenge", &[first, key, msg])?);
    let against = if e == ZERO { ZERO } else { less(&N, &e) };
    let got = plain(joined(times(&s, G), times(&against, point)));
    Ok(got.is_some_and(|(x, y)| !is_odd(&y) && x == r))
}

fn halves(sig: &[u8]) -> Option<(&[u8; 32], &[u8; 32])> {
    let (first, second) = sig.split_first_chunk::<32>()?;
    Some((first, second.try_into().ok()?))
}

// --- the key's encodings (hex, NIP-19 nsec) ---------------------------------------------------------------------------

const CHARSET: &[u8; 32] = b"qpzry9x8gf2tvdw0s3jn54khce6mua7l";

fn checked(values: impl Iterator<Item = u8>) -> u32 {
    const GEN: [u32; 5] = [
        0x3B6A_57B2,
        0x2650_8E6D,
        0x1EA1_19FA,
        0x3D42_33DD,
        0x2A14_62B3,
    ];
    let name = "nsec".bytes();
    let start = name
        .clone()
        .map(|c| c >> 5)
        .chain([0])
        .chain(name.map(|c| c & 31));
    let mut sum = 1_u32;
    for value in start.chain(values) {
        let top = sum >> 25;
        sum = ((sum & 0x01FF_FFFF) << 5) ^ u32::from(value);
        for (n, with) in GEN.iter().enumerate() {
            if top >> n & 1 == 1 {
                sum ^= with;
            }
        }
    }
    sum
}

// Returns: The bits of ``data`` (``from`` in each) as ``to`` in each: with ``pad`` the last filled up, else None when
//   something is left over.
fn bits(data: &[u8], from: u32, to: u32, pad: bool) -> Option<Vec<u8>> {
    let (mut held, mut n) = (0_u32, 0);
    let mut out = Vec::new();
    for value in data {
        held = (held << from | u32::from(*value)) & 0xFFFF;
        n += from;
        while n >= to {
            n -= to;
            out.push((held >> n & ((1 << to) - 1)) as u8);
        }
    }
    let rest = held << (to - n) & ((1 << to) - 1);
    if pad && n > 0 {
        out.push(rest as u8);
    } else if !pad && (n >= from || rest != 0) {
        return None;
    }
    Some(out)
}

#[pyfunction]
fn nsec(raw: &[u8]) -> String {
    let mut data = bits(raw, 8, 5, true).unwrap_or_default();
    let sum = checked(data.iter().copied().chain([0; 6])) ^ 1;
    data.extend((0..6).map(|n| (sum >> (5 * (5 - n)) & 31) as u8));
    let letters = data
        .iter()
        .map(|d| char::from(CHARSET[usize::from(d & 31)]));
    "nsec1".chars().chain(letters).collect()
}

fn is_hex(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| b.is_ascii_hexdigit())
}

fn from_hex(text: &str) -> Option<[u8; 32]> {
    let digits: Option<Vec<u32>> = text.chars().map(|c| c.to_digit(16)).collect();
    let digits = digits.filter(|all| all.len() == 64)?;
    let bytes: Vec<u8> = digits
        .as_chunks::<2>()
        .0
        .iter()
        .map(|[a, b]| (a * 16 + b) as u8)
        .collect();
    bytes.try_into().ok()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

// Returns: The secret ``value`` (without spaces around it) holds: 64 hex digits, or a bech32 "nsec".
fn read(value: &str) -> Option<Num> {
    let raw = if is_hex(value) {
        from_hex(value)?
    } else {
        // (Its letters all of one case; one past ASCII is in neither.)
        let is_one_case =
            value.to_ascii_lowercase() == value || value.to_ascii_uppercase() == value;
        let low = value.to_ascii_lowercase();
        let letters = low
            .strip_prefix("nsec1")
            .filter(|_| is_one_case && value.is_ascii())?;
        let of = |c: u8| CHARSET.iter().position(|had| *had == c).map(|n| n as u8);
        let data: Vec<u8> = letters.bytes().map(of).collect::<Option<_>>()?;
        if data.len() < 7 || checked(data.iter().copied()) != 1 {
            return None;
        }
        bits(&data[..data.len() - 6], 5, 8, false)?
            .try_into()
            .ok()?
    };
    Some(number(&raw)).filter(is_secret)
}

fn said(value: &Any<'_>) -> PyResult<String> {
    if value.is_truthy()? {
        Ok(strip(&str_of(value)?).to_owned())
    } else {
        Ok(String::new())
    }
}

// Returns: The secret ``value`` holds (64 hex digits, or a bech32 "nsec"); None when it is not a secp256k1 private key in
//   either.
#[pyfunction]
fn secret<'py>(value: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = value.py();
    let Some(d) = read(&said(value)?) else {
        return Ok(None);
    };
    let of = (PyBytes::new(py, &bytes_of(&d)), "big");
    py.get_type::<PyInt>()
        .call_method1("from_bytes", of)
        .map(Some)
}

// Returns: A private key made now, in the encoding of ``real`` (hex in its case, or nsec): the placeholder of a Nostr
//   key; None when ``real`` is not one.
#[pyfunction]
fn placeholder(real: &Any<'_>) -> PyResult<Option<String>> {
    let given = said(real)?;
    if read(&given).is_none() {
        return Ok(None);
    }
    let raw = loop {
        let raw = random(real.py(), 32)?;
        if <&[u8; 32]>::try_from(&raw[..]).is_ok_and(|raw| is_secret(&number(raw))) {
            break raw;
        }
    };
    let made = if is_hex(&given) {
        hex(&raw)
    } else {
        nsec(&raw)
    };
    let is_upper = given.bytes().any(|b| b.is_ascii_uppercase())
        && !given.bytes().any(|b| b.is_ascii_lowercase());
    Ok(Some(if is_upper { made.to_uppercase() } else { made }))
}

// --- events -----------------------------------------------------------------------------------------------------------

// Returns: ``value`` as JSON without spaces, its text as it is. Errors: Python's own.
fn dumped<'py>(value: &Any<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let py = value.py();
    let how = PyDict::new(py);
    how.set_item("separators", (",", ":"))?;
    how.set_item("ensure_ascii", false)?;
    let text = py
        .import("json")?
        .call_method("dumps", (value,), Some(&how))?;
    Ok(text.call_method1("encode", ("utf-8",))?.cast_into()?)
}

// Returns: ``held.get(key)``, None when it is not there.
fn at<'py>(held: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    Ok(held
        .get_item(key)?
        .unwrap_or_else(|| held.py().None().into_bound(held.py())))
}

fn id_of(event: &Dict<'_>) -> PyResult<[u8; 32]> {
    let py = event.py();
    let all = PyList::new(py, [0])?;
    for key in ["pubkey", "created_at", "kind", "tags", "content"] {
        all.append(at(event, key)?)?;
    }
    hashed(py, dumped(&all)?.as_bytes())
}

// Returns: NIP-01's id (sha256 of its serialization) of ``event``.
#[pyfunction]
fn event_id<'py>(event: &Dict<'py>) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(event.py(), &id_of(event)?))
}

// Returns: ``value`` when it is an event.
fn as_event<'py>(value: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    let Some(held) = as_dict(value) else {
        return Ok(None);
    };
    for key in ["id", "pubkey", "sig", "kind"] {
        if !held.contains(key)? {
            return Ok(None);
        }
    }
    let is_text = |key: &str| Ok::<_, PyErr>(at(&held, key)?.is_instance_of::<PyString>());
    Ok((is_text("pubkey")? && is_text("sig")?).then_some(held))
}

// A Nostr key whose events are signed again: its swap, the placeholder's public key (hex), the real secret.
struct Key<'py> {
    swap: Any<'py>,
    public: String,
    real: Num,
}

fn keys<'py>(swaps: &Any<'py>) -> PyResult<Vec<Key<'py>>> {
    let mut out = Vec::new();
    for swap in swaps.try_iter()? {
        let swap = swap?;
        if !is(&swap.getattr("kind")?, "nostr") {
            continue;
        }
        let key = |name: &str| Ok::<_, PyErr>(read(&said(&swap.getattr(name)?)?));
        if let (Some(mine), Some(real)) = (key("placeholder")?, key("value")?) {
            let public = hex(&bytes_of(&public_of(&mine).0));
            out.push(Key { swap, public, real });
        }
    }
    Ok(out)
}

// Returns: ``value`` with ``before`` in its text (and in what a list holds) now ``after``.
fn swapped<'py>(value: &Any<'py>, before: &str, after: &str, depth: usize) -> PyResult<Any<'py>> {
    if value.is_instance_of::<PyString>() {
        return value.call_method1("replace", (before, after));
    }
    let Ok(list) = value.cast::<PyList>() else {
        return Ok(value.clone());
    };
    let depth = below(depth)?;
    let out = PyList::empty(value.py());
    for one in list.iter() {
        out.append(swapped(&one, before, after, depth)?)?;
    }
    Ok(out.into_any())
}

// The event kinds signed again anywhere: what a chat bot posts (NIP-01's metadata and notes, NIP-04 and NIP-17's direct
// messages and their seals, NIP-09 deletions, NIP-18 reposts, NIP-25 reactions, NIP-29's group chat, its threads and
// replies and its moderation, NIP-22 comments) and Buzz's own kinds (40000 and up, its forum posts and comments 45001 and
// 45003 among them, as buzz-cli sends them). Never others: a real-signed event of a kind that is a credential somewhere
// (a NIP-46 signer's request, NIP-47 wallet requests, a zap request) is not made here.
fn is_posted(kind: u64) -> bool {
    matches!(kind, 0 | 1 | 4..=7 | 9..=16 | 1111 | 9000..=9030 | 40000..=49999)
}
// NIP-42's relay AUTH and NIP-98's HTTP auth: signed again only bound to where they go (is_bound).
const AUTH_KIND: u64 = 22242;
const HTTP_KIND: u64 = 27235;
// Blossom's upload auth (BUD-01, buzz-cli's file uploads): signed again only in an Authorization header, which goes to the
// account's own server alone (never in a message or a body, which a relay hands anyone who asks for its author's events).
const HEADER_KIND: u64 = 24242;

// Returns: The values of ``event``'s tags named ``name``.
fn tags<'py>(event: &Dict<'py>, name: &str) -> PyResult<Vec<Any<'py>>> {
    let mut out = Vec::new();
    if let Ok(all) = at(event, "tags")?.cast::<PyList>() {
        for tag in all.iter() {
            if let Ok(tag) = tag.cast::<PyList>()
                && tag.len() >= 2
                && is(&tag.get_item(0)?, name)
            {
                out.push(tag.get_item(1)?.str()?.into_any());
            }
        }
    }
    Ok(out)
}

// Where an event goes: a relay (the host the connection is to), a request (its URL and method), or anywhere else.
#[derive(Clone, Copy)]
enum Goes<'a> {
    Relay(&'a str),
    Request(&'a str, &'a str),
    Elsewhere,
}

fn split<'py>(url: &Any<'py>) -> PyResult<Any<'py>> {
    call(url.py(), "urllib.parse", "urlsplit", (url,))
}

fn upper<'py>(text: &Any<'py>) -> PyResult<Any<'py>> {
    text.call_method0("upper")
}

// Returns: Whether ``event`` is of a kind signed again anywhere, or is the AUTH (NIP-42) or HTTP auth (NIP-98) of where it
//   goes. Else (an AUTH for another relay, an HTTP auth for another request, or either in a body or an EVENT message) not.
fn is_bound(event: &Dict<'_>, goes: Goes<'_>) -> PyResult<bool> {
    let py = event.py();
    let kind = at(event, "kind")?;
    // (True is no kind; nor is a number none has.)
    let Some(kind) = kind
        .cast_exact::<PyInt>()
        .ok()
        .and_then(|n| n.extract::<u64>().ok())
    else {
        return Ok(false);
    };
    let judged = || -> PyResult<bool> {
        match goes {
            Goes::Relay(host) if kind == AUTH_KIND && !host.is_empty() => {
                let [relay] = &tags(event, "relay")?[..] else {
                    return Ok(false);
                };
                let named = split(relay)?.getattr("hostname")?;
                Ok(if named.is_truthy()? {
                    is(&named, host)
                } else {
                    host.is_empty()
                })
            }
            Goes::Request(url, method) if kind == HTTP_KIND && !url.is_empty() => {
                let (urls, methods) = (tags(event, "u")?, tags(event, "method")?);
                let ([to], [how]) = (&urls[..], &methods[..]) else {
                    return Ok(false);
                };
                if !upper(how)?.eq(upper(PyString::new(py, method).as_any())?)? {
                    return Ok(false);
                }
                let (got, want) = (split(to)?, split(PyString::new(py, url).as_any())?);
                for part in ["scheme", "hostname", "path", "query"] {
                    let of = |url: &Any<'_>| {
                        let value = url.getattr(part)?;
                        let none = part == "path" && !value.is_truthy()?;
                        Ok::<_, PyErr>(if none {
                            PyString::new(py, "/").into_any().unbind()
                        } else {
                            value.unbind()
                        })
                    };
                    if !of(&got)?.bind(py).eq(of(&want)?)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            _ => Ok(false),
        }
    };
    if is_posted(kind)
        || (kind == HEADER_KIND && matches!(goes, Goes::Request(url, _) if !url.is_empty()))
    {
        return Ok(true);
    }
    match judged() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(false),
        judged => judged,
    }
}

// Returns: ``event`` signed again with the real key of the one of ``keys`` whose placeholder signed it (its id and
//   signature checked first); None when none did, or when it is not of a kind signed again where it goes. ``ids`` is told
//   {real id: the id the jail made}.
fn again<'py>(
    event: &Any<'py>,
    keys: &[Key<'py>],
    used: &Any<'py>,
    ids: Option<&Any<'py>>,
    goes: Goes<'_>,
) -> PyResult<Option<Dict<'py>>> {
    let py = event.py();
    let Some(event) = as_event(event)? else {
        return Ok(None);
    };
    if !is_bound(&event, goes)? {
        return Ok(None);
    }
    let public = lower(&str_of(&at(&event, "pubkey")?)?);
    let Some(key) = keys.iter().find(|key| key.public == public) else {
        return Ok(None);
    };
    let mine = id_of(&event)?;
    let id = at(&event, "id")?;
    let signature = py
        .get_type::<PyBytes>()
        .call_method1("fromhex", (at(&event, "sig")?,));
    let signature: Vec<u8> = match signature {
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        signature => signature?.extract()?,
    };
    let known = from_hex(&key.public).unwrap_or_default();
    if lower(&str_of(&id)?) != hex(&mine) || !verify(py, &mine, &known, &signature)? {
        return Ok(None);
    }
    let out = event.copy()?;
    let real = hex(&bytes_of(&public_of(&key.real).0));
    out.set_item("pubkey", &real)?;
    for name in ["tags", "content"] {
        out.set_item(name, swapped(&at(&event, name)?, &key.public, &real, 0)?)?;
    }
    let made = id_of(&out)?;
    out.set_item("id", hex(&made))?;
    out.set_item("sig", hex(&signed(py, &made, key.real, None)?))?;
    if let Some(ids) = ids {
        ids.set_item(hex(&made), id.str()?)?;
    }
    used.call_method1("append", ((key.swap.getattr("account")?, "signature"),))?;
    Ok(Some(out))
}

// Returns: The JSON ``payload`` holds; None when it is none.
fn told<'py>(payload: &Bound<'py, PyBytes>) -> PyResult<Option<Any<'py>>> {
    match loads(payload.as_any()) {
        Err(e) if e.is_instance_of::<PyValueError>(payload.py()) => Ok(None),
        told => told.map(Some),
    }
}

fn names_a_key(payload: &Bound<'_, PyBytes>) -> bool {
    memchr::memmem::find(payload.as_bytes(), b"\"pubkey\"").is_some()
}

// Returns: A websocket text message from the jail to the relay (on host ``host``) with each event it signed with a
//   placeholder (["AUTH", event] for that relay, ["EVENT", event]) signed again; else as it was.
#[pyfunction]
#[pyo3(signature = (payload, swaps, used, ids, host=""))]
fn client_message<'py>(
    payload: Bound<'py, PyBytes>,
    swaps: &Any<'py>,
    used: &Any<'py>,
    ids: Option<&Any<'py>>,
    host: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    if !names_a_key(&payload) {
        return Ok(payload);
    }
    let keys = keys(swaps)?;
    let Some(told) = told(&payload)?.filter(|_| !keys.is_empty()) else {
        return Ok(payload);
    };
    let Some(list) = told.cast::<PyList>().ok().filter(|list| list.len() >= 2) else {
        return Ok(payload);
    };
    let first = list.get_item(0)?;
    let host = lower(host);
    let goes = match is(&first, "AUTH") {
        true => Goes::Relay(host.trim_end_matches('.')),
        false if is(&first, "EVENT") => Goes::Elsewhere,
        false => return Ok(payload),
    };
    let last = list.len() - 1;
    let Some(made) = again(&list.get_item(last)?, &keys, used, ids, goes)? else {
        return Ok(payload);
    };
    list.set_item(last, made)?;
    dumped(list)
}

// Returns: A websocket text message from the relay with the id of an event signed again here in its ["OK", id, ...] answer
//   told as the jail made it; else as it was.
#[pyfunction]
fn server_message<'py>(
    payload: Bound<'py, PyBytes>,
    ids: &Any<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    if !ids.is_truthy()? || !payload.as_bytes().starts_with(b"[\"OK\"") {
        return Ok(payload);
    }
    let Some(told) = told(&payload)? else {
        return Ok(payload);
    };
    let Some(list) = told.cast::<PyList>().ok().filter(|list| list.len() >= 2) else {
        return Ok(payload);
    };
    let mine = match ids.get_item(list.get_item(1)?) {
        Err(e) if e.is_instance_of::<PyKeyError>(ids.py()) => return Ok(payload),
        mine => mine?,
    };
    list.set_item(1, mine)?;
    dumped(list)
}

// Returns: An HTTP header's value with a NIP-98 "Nostr <base64 event>" signed again when it is for this request (``url``,
//   ``method``); else as it was.
#[pyfunction]
#[pyo3(signature = (value, swaps, used, url="", method=""))]
fn header<'py>(
    value: Bound<'py, PyString>,
    swaps: &Any<'py>,
    used: &Any<'py>,
    url: &str,
    method: &str,
) -> PyResult<Bound<'py, PyString>> {
    let py = value.py();
    let given: Text = value.extract()?;
    let bytes: &[u8] = given.as_ref();
    let Some((word, event)) = bytes.split_at_checked(6) else {
        return Ok(value);
    };
    if !word.eq_ignore_ascii_case(b"nostr ") {
        return Ok(value);
    }
    let how = PyDict::new(py);
    how.set_item("validate", true)?;
    let read = || -> PyResult<Any<'py>> {
        let event = Text::part(event).into_pyobject(py)?.call_method0("strip")?;
        loads(
            &py.import("base64")?
                .call_method("b64decode", (event,), Some(&how))?,
        )
    };
    let event = match read() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(value),
        event => event?,
    };
    let Some(made) = again(
        &event,
        &keys(swaps)?,
        used,
        None,
        Goes::Request(url, method),
    )?
    else {
        return Ok(value);
    };
    let made = call(py, "base64", "b64encode", (dumped(&made)?,))?;
    let made: String = made.call_method1("decode", ("ascii",))?.extract()?;
    Ok(PyString::new(
        py,
        &format!("{}{made}", String::from_utf8_lossy(word)),
    ))
}

// Returns: A JSON request body that is an event (or a list holding events) with each the jail signed signed again; else as
//   it was.
#[pyfunction]
fn body<'py>(
    data: Bound<'py, PyBytes>,
    swaps: &Any<'py>,
    used: &Any<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    if !names_a_key(&data) {
        return Ok(data);
    }
    let keys = keys(swaps)?;
    let Some(told) = told(&data)?.filter(|_| !keys.is_empty()) else {
        return Ok(data);
    };
    if let Some(made) = again(&told, &keys, used, None, Goes::Elsewhere)? {
        return dumped(&made);
    }
    let Ok(list) = told.cast::<PyList>() else {
        return Ok(data);
    };
    let mut is_changed = false;
    for (n, one) in list.iter().enumerate() {
        if let Some(made) = again(&one, &keys, used, None, Goes::Elsewhere)? {
            list.set_item(n, made)?;
            is_changed = true;
        }
    }
    if is_changed { dumped(list) } else { Ok(data) }
}

// What harness/entries/key_nostr.py calls.
#[pymodule(name = "key_nostr")]
pub mod part {
    #[pymodule_export]
    use super::{
        body, client_message, event_id, header, nsec, placeholder, public_key, secret,
        server_message, sign, verify,
    };
}

#[cfg(test)]
mod tests {
    use super::{G, N, ONE, less, lifted, plain, times};

    #[test]
    fn a_point_and_its_opposite_make_none() {
        assert_eq!(plain(times(&ONE, G)), Some(G));
        assert_eq!(times(&N, G), None);
        let last = plain(times(&less(&N, &ONE), G));
        assert_eq!(last.map(|p| p.0), Some(G.0));
        assert_eq!(lifted(G.0), Some(G));
    }
}
