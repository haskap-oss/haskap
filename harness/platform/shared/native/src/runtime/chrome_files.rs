// harness/platform/shared/native/src/runtime/chrome_files.rs
// Purpose: The files Google Chrome's installs are checked by, taken apart: a named resource of a Windows program,
//   an ASCII-armored OpenPGP key and its first packet, and Debian's package and release lists. Nothing here
//   decides whether a file is right: harness/runtime/toolchain_install.py holds each to its pin.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/runtime/toolchain_install.py.

use std::ops::Range;

use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use crate::pyre;

const BEGIN: &str = "-----BEGIN PGP PUBLIC KEY BLOCK-----";
const END: &str = "-----END PGP PUBLIC KEY BLOCK-----";

// Returns: The two- and four-byte numbers at ``at`` of ``head``; None beyond its end.
fn short(head: &[u8], at: usize) -> Option<usize> {
    let two = head.get(at..at.checked_add(2)?)?;
    Some(u16::from_le_bytes(two.try_into().ok()?).into())
}
fn long(head: &[u8], at: usize) -> Option<u32> {
    let four = head.get(at..at.checked_add(4)?)?;
    Some(u32::from_le_bytes(four.try_into().ok()?))
}
fn long_at(head: &[u8], at: usize) -> Option<usize> {
    usize::try_from(long(head, at)?).ok()
}

// The resource folder of a program: its first bytes, and where in them the folder begins.
struct Resources<'a> {
    head: &'a [u8],
    raw: usize,
    // The name looked for, in capitals.
    name: String,
}

// Why a walk ended without a resource: there is none below that folder, or the bytes are not what they should be
// (which ends the whole walk).
enum Not {
    Here,
    Right,
}

impl Resources<'_> {
    // Returns: The name a folder entry's label at ``off`` gives, in capitals. None: it is no text.
    fn label(&self, off: usize) -> Option<String> {
        let at = self.raw.checked_add(off)?;
        let n = short(self.head, at)?;
        // One that goes on beyond the bytes held is read as far as it goes, and half a letter is none.
        let from = (at + 2).min(self.head.len());
        let held = &self.head[from..(at + 2 + 2 * n).min(self.head.len())];
        if held.len() % 2 != 0 {
            return None;
        }
        let units: Vec<u16> = held
            .chunks_exact(2)
            .map(|b| u16::from_le_bytes([b[0], b[1]]))
            .collect();
        Some(String::from_utf16(&units).ok()?.to_uppercase())
    }

    // Returns: Where the first resource with the name is told, below the folder at ``off`` (``depth`` 0 types,
    //   1 names, 2 languages).
    fn walk(&self, off: usize, depth: u8, named: bool) -> Result<usize, Not> {
        let at = self.raw.checked_add(off).ok_or(Not::Right)?;
        if self.head.len() < at.saturating_add(16) {
            return Err(Not::Right);
        }
        let count = |at| short(self.head, at).ok_or(Not::Right);
        for i in 0..count(at + 12)? + count(at + 14)? {
            let ident = long(self.head, at + 16 + 8 * i).ok_or(Not::Right)?;
            let data = long(self.head, at + 20 + 8 * i).ok_or(Not::Right)?;
            let below = |n: u32| usize::try_from(n & 0x7FFF_FFFF).map_err(|_| Not::Right);
            let this = named
                || (depth == 1
                    && ident & 0x8000_0000 != 0
                    && self.label(below(ident)?).ok_or(Not::Right)? == self.name);
            if data & 0x8000_0000 != 0 {
                if depth < 2 {
                    match self.walk(below(data)?, depth + 1, this) {
                        Err(Not::Here) => {}
                        ended => return ended,
                    }
                }
            } else if this {
                return below(data);
            }
        }
        Err(Not::Here)
    }
}

// Returns: (file offset, size) of the resource named ``name`` in the program whose first bytes are ``head``.
fn resource(head: &[u8], name: &str) -> Option<(i64, i64)> {
    let pe = long_at(head, 0x3C)?;
    if head.get(pe..pe.checked_add(4)?)? != b"PE\0\0" {
        return None;
    }
    let (count, opt) = (short(head, pe + 6)?, short(head, pe + 20)?);
    let mut found = None;
    for i in 0..count {
        let row = pe + 24 + opt + 40 * i;
        let (va, raw) = (long(head, row + 12)?, long(head, row + 20)?);
        let called = head.get(row..row + 8)?;
        let end = called.iter().rposition(|b| *b != 0).map_or(0, |at| at + 1);
        if &called[..end] == b".rsrc" {
            found = Some((va, raw));
        }
    }
    let (va, raw) = found?;
    let start = usize::try_from(raw).ok()?;
    let there = Resources {
        head,
        raw: start,
        name: name.to_uppercase(),
    };
    let at = start.checked_add(there.walk(0, 0, false).ok()?)?;
    let (rva, size) = (long(head, at)?, long(head, at.checked_add(4)?)?);
    Some((i64::from(raw) + i64::from(rva) - i64::from(va), size.into()))
}

// Returns: (file offset, size) of the resource named ``name`` (any type and language) in the PE file whose first
//   bytes are ``head``; None when it is not there, or not inside them.
#[pyfunction]
fn pe_resource(py: Python<'_>, head: &[u8], name: &str) -> Option<(i64, i64)> {
    py.detach(|| resource(head, name))
}

// Returns: The base64 text an ASCII-armored OpenPGP public key block holds; None when it is no such block.
#[pyfunction]
fn armored(text: &str) -> Option<String> {
    let lines = pyre::lines(pyre::strip(text));
    let start = lines.iter().position(|l| *l == BEGIN)?;
    let end = lines.iter().position(|l| *l == END)?;
    let mut body = lines.get(start + 1..end).unwrap_or_default();
    // The armor's own lines, up to an empty one.
    while let [first, rest @ ..] = body {
        if pyre::strip(first).is_empty() || !first.contains(':') {
            break;
        }
        body = rest;
    }
    Some(
        body.iter()
            .filter(|l| !l.starts_with('='))
            .map(|l| pyre::strip(l))
            .collect(),
    )
}

// Returns: Where the first packet's contents are in ``packets``; None when its length cannot be told.
// Errors: IndexError when they end before the length does.
fn packet(packets: &[u8]) -> PyResult<Option<Range<usize>>> {
    let byte = |at: usize| {
        packets
            .get(at)
            .copied()
            .ok_or_else(|| PyIndexError::new_err("index out of range"))
    };
    // The number the bytes there make, as many as there are.
    let number = |at: usize, n: usize| {
        let from = at.min(packets.len());
        packets[from..(at + n).min(packets.len())]
            .iter()
            .fold(0, |all, b| all << 8 | usize::from(*b))
    };
    let tag = byte(0)?;
    let (size, at) = if tag & 0x40 != 0 {
        match usize::from(byte(1)?) {
            first @ 0..192 => (first, 2),
            first @ 192..224 => (((first - 192) << 8) + usize::from(byte(2)?) + 192, 3),
            _ => (number(2, 4), 6),
        }
    } else {
        match tag & 3 {
            0 => (number(1, 1), 2),
            1 => (number(1, 2), 3),
            2 => (number(1, 4), 5),
            _ => return Ok(None),
        }
    };
    let from = at.min(packets.len());
    Ok(Some(
        from..at.saturating_add(size).min(packets.len()).max(from),
    ))
}

// Returns: The contents of the first OpenPGP packet; None when its length cannot be told. Neither its tag nor
//   the key's version is looked at.
// Errors: IndexError for an empty or cut one.
#[pyfunction]
fn first_packet<'py>(py: Python<'py>, packets: &[u8]) -> PyResult<Option<Bound<'py, PyBytes>>> {
    Ok(packet(packets)?.map(|at| PyBytes::new(py, &packets[at])))
}

// Returns: Each (field, value) of a stanza, a line that goes on with an earlier field left out.
fn fields(block: &str) -> impl Iterator<Item = (&str, &str)> {
    let lines = pyre::lines(block)
        .into_iter()
        .filter(|l| !l.starts_with(' '));
    lines.filter_map(|l| l.split_once(": "))
}

// Returns: The fields of the last stanza of a Debian Packages list whose Package is ``name``, or {}.
#[pyfunction]
fn stanza<'py>(py: Python<'py>, packages: &str, name: &str) -> PyResult<Bound<'py, PyDict>> {
    // The last field of a name is the one that counts.
    let is_it = |block: &&str| {
        let called = fields(block).filter(|f| f.0 == "Package").last();
        called.is_some_and(|f| f.1 == name)
    };
    let block = py.detach(|| packages.rsplit("\n\n").find(is_it));
    let out = PyDict::new(py);
    for (field, value) in block.into_iter().flat_map(fields) {
        out.set_item(field, value)?;
    }
    Ok(out)
}

// Returns: {path: (sha256, size)} from the SHA256 section of a Debian Release file, which ends at the next field.
#[pyfunction]
fn sha256_section<'py>(py: Python<'py>, index: &str) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    let rest = match index.strip_prefix("SHA256:") {
        Some(rest) => rest,
        None => index.split_once("\nSHA256:").map_or("", |(_, rest)| rest),
    };
    for line in pyre::lines(rest).into_iter().skip(1) {
        if line.chars().next().is_some_and(|c| !pyre::is_space(c)) {
            break;
        }
        let parts: Vec<&str> = crate::py::words(line).collect();
        if let [sha, size, path] = parts[..]
            && size.chars().all(pyre::is_digit)
        {
            let size = py.get_type::<pyo3::types::PyInt>().call1((size,))?;
            out.set_item(path, (sha, size))?;
        }
    }
    Ok(out)
}

#[pymodule(name = "chrome_files")]
pub mod part {
    #[pymodule_export]
    use super::{armored, first_packet, pe_resource, sha256_section, stanza};
}
