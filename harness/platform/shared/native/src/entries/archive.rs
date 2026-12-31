// harness/platform/shared/native/src/entries/archive.rs
// Purpose: Reads a tar archive as Python's tarfile does (ustar, GNU's long names and sparse files, pax headers), member
//   by member, from a file object Python opened (a gzip, xz or bzip2 one decompresses itself) or a file entries/packed.rs
//   opens, read as it comes.
// Used by: entries/unpack.rs.

// (Windows makes no link, so what follows them is not used there.)
#![cfg_attr(not(unix), allow(dead_code))]

use std::io::{ErrorKind, Read};

use indexmap::IndexMap;
use pyo3::exceptions::{PyEOFError, PyOverflowError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::data::below;
use crate::py::error_of;

const BLOCK: usize = 512;
// How much is read at once.
const AT_ONCE: usize = 256 * 1024;

// Returns: Python's tarfile.ReadError saying ``why``.
pub fn damaged(why: &str) -> PyErr {
    Python::attach(|py| {
        let class = py.import("tarfile").and_then(|t| t.getattr("ReadError"));
        match class.and_then(|c| c.call1((why,))) {
            Ok(error) => PyErr::from_value(error),
            Err(e) => e,
        }
    })
}

// Returns: ``error``, or the ReadError saying it when it is what Python raises for compressed data that is damaged or
//   ends too soon, so that an archive is refused in one way whatever is wrong with it.
fn told(py: Python<'_>, error: PyErr) -> PyErr {
    let class = error.get_type(py);
    let named = |n: &str| class.name().is_ok_and(|c| c == n);
    let of = |n: &str| class.module().is_ok_and(|m| m == n);
    if named("error") && of("zlib") {
        damaged(&format!("zlib error: {}", error.value(py)))
    } else if named("ZstdError") {
        damaged(&format!(
            "it could not be decompressed: {}",
            error.value(py)
        ))
    } else if named("LZMAError") || error.is_instance_of::<PyEOFError>(py) {
        damaged(&error.value(py).to_string())
    } else {
        error
    }
}

// An open archive and the piece of it last read: a file object of Python's, or what Rust reads by itself.
pub struct Held {
    way: Way,
    // How much more may be read of it, and what is raised when there is more.
    most: Option<(u64, String)>,
}

enum Way {
    Python {
        file: Py<PyAny>,
        piece: Py<PyBytes>,
    },
    Own {
        read: Box<dyn Read + Send + Sync>,
        piece: Vec<u8>,
    },
}

// Opens an archive again from its start.
pub type Opening = Box<dyn Fn() -> PyResult<Held> + Send + Sync>;

impl Held {
    pub fn python(file: &Bound<'_, PyAny>) -> Self {
        let (file, piece) = (file.clone().unbind(), PyBytes::new(file.py(), b"").unbind());
        Held {
            way: Way::Python { file, piece },
            most: None,
        }
    }

    pub fn own(read: Box<dyn Read + Send + Sync>) -> Self {
        let piece = Vec::new();
        Held {
            way: Way::Own { read, piece },
            most: None,
        }
    }

    // Returns: It, refused with ``why`` once more than ``most`` bytes are read of it.
    pub fn at_most(mut self, most: u64, why: String) -> Self {
        self.most = Some((most, why));
        self
    }

    // Reads the next piece. Returns: How long it is, 0 at the end.
    fn more(&mut self) -> PyResult<usize> {
        let got = self.piece()?;
        if let Some((left, why)) = &mut self.most {
            *left = left.checked_sub(got as u64).ok_or_else(|| {
                error_of("harness.runtime.toolchain_install", "InstallError", why)
            })?;
        }
        Ok(got)
    }

    fn piece(&mut self) -> PyResult<usize> {
        match &mut self.way {
            Way::Python { file, piece } => Python::attach(|py| {
                // (read1: what could be read is handed over first, and an error only met when more is asked for, so
                // that what follows the archive's own end does not matter.)
                let read = file.bind(py).call_method1("read1", (AT_ONCE,));
                let read = read.map_err(|e| told(py, e))?;
                *piece = read.cast_into::<PyBytes>()?.unbind();
                Ok(piece.as_bytes(py).len())
            }),
            Way::Own { read, piece } => {
                piece.resize(AT_ONCE, 0);
                let got = loop {
                    match read.read(piece) {
                        Err(e) if e.kind() == ErrorKind::Interrupted => {}
                        Err(e) => {
                            piece.clear();
                            return Err(match e.raw_os_error() {
                                Some(_) => Python::attach(|py| crate::files::unnamed(py, &e)),
                                None => damaged(&e.to_string()),
                            });
                        }
                        Ok(got) => break got,
                    }
                };
                piece.truncate(got);
                Ok(got)
            }
        }
    }

    // Hands ``to`` bytes ``from`` up to ``end`` of the piece last read.
    fn give(
        &self,
        from: usize,
        end: usize,
        to: &mut (impl FnMut(&[u8]) -> PyResult<()> + Send),
    ) -> PyResult<()> {
        match &self.way {
            Way::Own { piece, .. } => to(piece.get(from..end).unwrap_or_default()),
            Way::Python { piece, .. } => Python::attach(|py| {
                let held = piece.bind(py).as_bytes();
                let held = held.get(from..end).unwrap_or_default();
                // (Small pieces are taken where they are; a large one is written while others run.)
                if held.len() < 16 * 1024 {
                    to(held)
                } else {
                    py.detach(|| to(held))
                }
            }),
        }
    }
}

// The archive as it is read, from ``from`` in the piece ``long`` bytes long. ``at`` is where the next byte read is in it.
struct Source {
    held: Held,
    from: usize,
    long: usize,
    at: u64,
    // None: Python's own file object, which goes to any place itself.
    again: Option<Opening>,
}

impl Source {
    fn new(held: Held, again: Option<Opening>) -> Self {
        Source {
            held,
            from: 0,
            long: 0,
            at: 0,
            again,
        }
    }

    // Returns: Whether there is more to read, the next piece of it read when the last one is.
    fn more(&mut self) -> PyResult<bool> {
        if self.from < self.long {
            return Ok(true);
        }
        (self.from, self.long) = (0, 0);
        self.long = self.held.more()?;
        Ok(self.long > 0)
    }

    // Returns: Up to ``n`` bytes; fewer only at the end.
    fn read(&mut self, n: usize) -> PyResult<Vec<u8>> {
        let mut out = Vec::with_capacity(n.min(AT_ONCE));
        self.each(n as u64, |piece| {
            out.extend_from_slice(piece);
            Ok(())
        })?;
        Ok(out)
    }

    // Hands ``to`` the next ``n`` bytes in pieces. Returns: How many there were.
    fn each(&mut self, n: u64, mut to: impl FnMut(&[u8]) -> PyResult<()> + Send) -> PyResult<u64> {
        let mut left = n;
        while left > 0 && self.more()? {
            let many = whole(left).min(self.long - self.from);
            self.held.give(self.from, self.from + many, &mut to)?;
            self.from += many;
            self.at += many as u64;
            left -= many as u64;
        }
        Ok(n - left)
    }

    fn seek(&mut self, to: u64) -> PyResult<()> {
        let back = self.at - self.from as u64;
        if to >= back && to <= back + self.long as u64 {
            self.from = whole(to - back);
            self.at = to;
            return Ok(());
        }
        let Way::Python { file, .. } = &self.held.way else {
            return self.go_to(to);
        };
        if self.again.is_some() {
            return self.go_to(to);
        }
        // (What a file object can go to; a compressed one reads on, or again from its start.)
        Python::attach(|py| {
            let gone = file.bind(py).call_method1("seek", (to,));
            gone.map(|_| ()).map_err(|e| told(py, e))
        })?;
        (self.from, self.long, self.at) = (0, 0, to);
        Ok(())
    }

    // Reads on to ``to``, from the start again for what is behind (the end when it ends before that).
    fn go_to(&mut self, to: u64) -> PyResult<()> {
        if to < self.at
            && let Some(again) = &self.again
        {
            self.held = again()?;
            (self.from, self.long, self.at) = (0, 0, 0);
        }
        let on = to.saturating_sub(self.at);
        self.each(on, |_| Ok(()))?;
        Ok(())
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    File,
    Folder,
    Link,
    HardLink,
    Special,
    // One tarfile has no name for: extractfile reads it as a file.
    Unknown,
}

// When a member was changed: whole seconds as its header has them, or a pax header's fraction.
#[derive(Clone, Copy, Debug)]
pub enum Time {
    Whole(i128),
    Fraction(f64),
}

impl Time {
    // Returns: The time as the system takes it. Errors: Python's own, for one it cannot hold.
    pub fn system(self) -> PyResult<std::time::SystemTime> {
        let too_large = || PyOverflowError::new_err("timestamp out of range for platform time_t");
        let (seconds, nanos) = match self {
            Time::Whole(s) => (i64::try_from(s).map_err(|_| too_large())?, 0),
            Time::Fraction(f) => {
                let whole = f.floor();
                if whole.is_nan() || whole.abs() >= 9.2e18 {
                    return Err(too_large());
                }
                (
                    whole as i64,
                    (((f - whole) * 1e9).floor() as u32).min(999_999_999),
                )
            }
        };
        let away = std::time::Duration::from_secs(seconds.unsigned_abs());
        let start = std::time::UNIX_EPOCH;
        let at = if seconds < 0 {
            start.checked_sub(away)
        } else {
            start.checked_add(away)
        };
        at.and_then(|t| t.checked_add(std::time::Duration::from_nanos(nanos.into())))
            .ok_or_else(too_large)
    }
}

// One member of the archive.
#[derive(Clone, Debug)]
pub struct Member {
    pub name: Vec<u8>,
    pub link: Vec<u8>,
    pub mode: i128,
    pub size: i128,
    pub time: Time,
    kind: u8,
    // Where its header is, and its data.
    pub offset: u64,
    data: u64,
    // The parts of a sparse file that are kept: (where, how many bytes).
    sparse: Option<Vec<(i128, i128)>>,
}

impl Member {
    pub fn kind(&self) -> Kind {
        match self.kind {
            b'0' | 0 | b'7' | b'S' => Kind::File,
            b'5' => Kind::Folder,
            b'2' => Kind::Link,
            b'1' => Kind::HardLink,
            b'3' | b'4' | b'6' | b'L' | b'K' => Kind::Special,
            _ => Kind::Unknown,
        }
    }

    fn holds_data(&self) -> bool {
        matches!(self.kind(), Kind::File | Kind::Unknown)
    }

    fn cut_slashes(&mut self) {
        if self.kind() == Kind::Folder {
            cut_end(&mut self.name);
        }
    }

    // Takes what pax headers ``all`` say in place of the member's own header.
    fn told(&mut self, all: &Headers) -> Result<(), Stop> {
        let whole = |v: &[u8]| number(v).ok_or_else(|| Stop::Raised(damaged("invalid header")));
        for (key, value) in all {
            match key.as_slice() {
                b"GNU.sparse.name" => self.name.clone_from(value),
                b"GNU.sparse.size" | b"GNU.sparse.realsize" => self.size = whole(value)?,
                b"size" => self.size = number(value).unwrap_or(0),
                b"mtime" => self.time = Time::Fraction(fraction(value)),
                b"linkpath" => self.link.clone_from(value),
                b"path" => {
                    self.name.clone_from(value);
                    cut_end(&mut self.name);
                }
                _ => {}
            }
        }
        Ok(())
    }
}

fn cut_end(name: &mut Vec<u8>) {
    while name.last() == Some(&b'/') {
        name.pop();
    }
}

type Headers = IndexMap<Vec<u8>, Vec<u8>>;

// Why no member was read: the archive's end, a header that is none (its first one decides what that means),
// a broken one after one that belongs to it, or what Python's own reading raised.
enum Stop {
    End,
    Invalid(&'static str),
    Broken(String),
    Raised(PyErr),
}

impl From<PyErr> for Stop {
    fn from(error: PyErr) -> Self {
        Stop::Raised(error)
    }
}

const INVALID: Stop = Stop::Invalid("invalid header");

// Returns: ``count`` made up to whole blocks.
fn blocks(count: i128) -> Result<u64, Stop> {
    if count < 0 {
        return Err(Stop::Invalid("invalid offset"));
    }
    let whole = u64::try_from(count).ok();
    whole
        .and_then(|n| n.checked_next_multiple_of(BLOCK as u64))
        .ok_or_else(|| Stop::Raised(damaged("unexpected end of data")))
}

fn whole(n: u64) -> usize {
    usize::try_from(n).unwrap_or(usize::MAX)
}

// Returns: ``text`` as int() reads it in base ``base`` (8 or 10), or None for what is no number (or a longer one
//   than any file has).
fn digits(text: &[u8], base: u32) -> Option<i128> {
    let text = std::str::from_utf8(text).ok()?;
    let text = text.trim_matches(crate::py::is_space);
    let (sign, mut rest) = match text.as_bytes().first()? {
        b'-' => (-1, &text[1..]),
        b'+' => (1, &text[1..]),
        _ => (1, text),
    };
    if base == 8 && (rest.starts_with("0o") || rest.starts_with("0O")) {
        rest = &rest[2..];
        rest = rest.strip_prefix('_').unwrap_or(rest);
    }
    let between = !rest.starts_with('_') && !rest.ends_with('_') && !rest.contains("__");
    if !between || rest.starts_with(['+', '-']) {
        return None;
    }
    i128::from_str_radix(&rest.replace('_', ""), base)
        .ok()
        .map(|n| n * sign)
}

fn number(text: &[u8]) -> Option<i128> {
    digits(text, 10)
}

// Returns: ``text`` as float() reads it, 0 for what is none.
fn fraction(text: &[u8]) -> f64 {
    let read = |py: Python<'_>| -> PyResult<f64> {
        let text = String::from_utf8_lossy(text);
        py.import("builtins")?
            .getattr("float")?
            .call1((text,))?
            .extract()
    };
    let plain = |t: &&str| {
        t.bytes()
            .all(|b| b.is_ascii_digit() || b == b'.' || b == b'-')
    };
    match std::str::from_utf8(text).ok().filter(plain) {
        Some(t) => t.parse().unwrap_or(0.0),
        None => Python::attach(read).unwrap_or(0.0),
    }
}

// Returns: The number in header field ``field``.
fn field(field: &[u8]) -> Result<i128, Stop> {
    let first = *field
        .first()
        .ok_or_else(|| Stop::Raised(damaged("unexpected end of data")))?;
    if first == 0o200 || first == 0o377 {
        let n = field[1..].iter().fold(0, |n, b| (n << 8) + i128::from(*b));
        let all = 1i128 << (8 * (field.len() - 1));
        return Ok(if first == 0o377 { n - all } else { n });
    }
    let text = named(field);
    if !text.is_ascii() {
        return Err(INVALID);
    }
    if text.iter().all(|b| crate::py::is_space((*b).into())) {
        return Ok(0);
    }
    digits(text, 8).ok_or(INVALID)
}

// Returns: The text in field ``field``, up to its first NUL.
fn named(field: &[u8]) -> &[u8] {
    &field[..field.iter().position(|b| *b == 0).unwrap_or(field.len())]
}

// Returns: The parts kept that the headers in ``held`` name, ``most`` of them, from byte ``pos``.
fn kept_parts(held: &[u8], pos: usize, most: usize) -> Result<Vec<(i128, i128)>, Stop> {
    let at = |i: usize| field(held.get(i..i + 12).unwrap_or_default());
    (0..most)
        .map(|i| Ok((at(pos + i * 24)?, at(pos + i * 24 + 12)?)))
        .collect()
}

pub struct Tar {
    source: Source,
    // Where the next header is.
    offset: u64,
    globals: Headers,
    // The members read so far.
    pub members: Vec<Member>,
    ended: bool,
}

impl Tar {
    // Returns: The archive in Python's file object ``file``, read from its start.
    pub fn new(file: &Bound<'_, PyAny>) -> PyResult<Self> {
        file.call_method1("seek", (0,))?;
        Ok(Tar::read_from(Source::new(Held::python(file), None)))
    }

    // Returns: The archive that ``opening`` opens, read as it comes.
    pub fn open(opening: Opening) -> PyResult<Self> {
        let held = opening()?;
        Ok(Tar::read_from(Source::new(held, Some(opening))))
    }

    fn read_from(source: Source) -> Self {
        Tar {
            source,
            offset: 0,
            globals: Headers::new(),
            members: Vec::new(),
            ended: false,
        }
    }

    // Returns: The next member, None after the last. Errors: Python's tarfile.ReadError; what reading raised.
    pub fn next(&mut self) -> PyResult<Option<Member>> {
        if self.ended {
            return Ok(None);
        }
        if self.offset != self.source.at {
            if self.offset == 0 {
                self.ended = true;
                return Ok(None);
            }
            self.source.seek(self.offset - 1)?;
            if self.source.read(1)?.is_empty() {
                return Err(damaged("unexpected end of data"));
            }
        }
        let read = self.member(true, 0);
        let first = self.offset == 0;
        match read {
            Ok(member) => {
                self.members.push(member.clone());
                return Ok(Some(member));
            }
            Err(Stop::Invalid(why)) if first => {
                let why = if why == "empty header" {
                    "empty file"
                } else {
                    why
                };
                return Err(damaged(why));
            }
            Err(Stop::Broken(why)) => return Err(damaged(&why)),
            Err(Stop::Raised(error)) => return Err(error),
            Err(Stop::End | Stop::Invalid(_)) => {}
        }
        self.ended = true;
        Ok(None)
    }

    // Reads the members still to come.
    pub fn read_all(&mut self) -> PyResult<()> {
        while self.next()?.is_some() {}
        Ok(())
    }

    // Returns: The member whose header is next. ``folders``: an old header's name that ends with / is a folder's.
    fn member(&mut self, folders: bool, depth: usize) -> Result<Member, Stop> {
        let depth = below(depth)?;
        let head = self.source.read(BLOCK)?;
        if head.is_empty() {
            return Err(Stop::Invalid("empty header"));
        }
        if head.len() != BLOCK {
            return Err(Stop::Invalid("truncated header"));
        }
        if head.iter().all(|b| *b == 0) {
            return Err(Stop::End);
        }
        let sums = |of: fn(u8) -> i128| {
            let all: i128 = head.iter().map(|b| of(*b)).sum();
            all - head[148..156].iter().map(|b| of(*b)).sum::<i128>() + 256
        };
        let sum = field(&head[148..156])?;
        if sum != sums(i128::from) && sum != sums(|b| (b as i8).into()) {
            return Err(Stop::Invalid("bad checksum"));
        }
        let mut made = Member {
            name: named(&head[..100]).into(),
            mode: field(&head[100..108])?,
            size: 0,
            time: Time::Whole(0),
            kind: head[156],
            link: named(&head[157..257]).into(),
            offset: self.source.at - BLOCK as u64,
            data: 0,
            sparse: None,
        };
        for owner in [108..116, 116..124] {
            field(&head[owner])?;
        }
        made.size = field(&head[124..136])?;
        made.time = Time::Whole(field(&head[136..148])?);
        for device in [329..337, 337..345] {
            field(&head[device])?;
        }
        if folders && made.kind == 0 && made.name.ends_with(b"/") {
            made.kind = b'5';
        }
        let mut sparse = (Vec::new(), false, 0);
        if made.kind == b'S' {
            sparse = (
                kept_parts(&head, 386, 4)?,
                head[482] != 0,
                field(&head[483..495])?,
            );
        }
        made.cut_slashes();
        let prefix = named(&head[345..500]);
        if !prefix.is_empty() && !b"LKS".contains(&made.kind) {
            made.name = [prefix, b"/", &made.name].concat();
        }
        match made.kind {
            b'L' | b'K' => self.long_name(&made, depth),
            b'S' => self.old_sparse(made, sparse),
            b'x' | b'g' | b'X' => self.pax(&made, depth),
            _ => {
                made.data = self.source.at;
                self.offset = made.data;
                if made.holds_data() {
                    self.offset = made.data.saturating_add(blocks(made.size)?);
                }
                made.told(&self.globals)?;
                made.cut_slashes();
                Ok(made)
            }
        }
    }

    // Returns: The member after a header that belongs to it.
    fn belonging(&mut self, depth: usize) -> Result<Member, Stop> {
        self.member(false, depth).map_err(|stop| match stop {
            Stop::End => Stop::Broken("end of file header".into()),
            Stop::Invalid(why) => Stop::Broken(why.into()),
            other => other,
        })
    }

    // Returns: The member whose long name (or link) header ``own`` holds.
    fn long_name(&mut self, own: &Member, depth: usize) -> Result<Member, Stop> {
        let held = self.source.read(whole(blocks(own.size)?))?;
        let mut next = self.belonging(depth)?;
        next.offset = own.offset;
        let name = named(&held).to_vec();
        if own.kind == b'L' {
            next.name = name;
        } else {
            next.link = name;
        }
        if next.kind() == Kind::Folder && next.name.ends_with(b"/") {
            next.name.pop();
        }
        Ok(next)
    }

    // Returns: Sparse member ``made`` with the rest of its parts, in the blocks after its header.
    fn old_sparse(
        &mut self,
        mut made: Member,
        (mut parts, mut more, size): (Vec<(i128, i128)>, bool, i128),
    ) -> Result<Member, Stop> {
        while more {
            let held = self.source.read(BLOCK)?;
            let further = kept_parts(&held, 0, 21)?;
            parts.extend(further.into_iter().filter(|p| p.0 != 0 && p.1 != 0));
            more = held.get(504).is_some_and(|b| *b != 0);
        }
        made.sparse = Some(parts);
        made.data = self.source.at;
        self.offset = made.data.saturating_add(blocks(made.size)?);
        made.size = size;
        Ok(made)
    }

    // Returns: The member that pax header ``own`` tells of.
    fn pax(&mut self, own: &Member, depth: usize) -> Result<Member, Stop> {
        let held = self.source.read(whole(blocks(own.size)?))?;
        let lines = pax_lines(&held)?;
        let mut all = self.globals.clone();
        for (key, value) in &lines {
            all.insert(key.to_vec(), value.to_vec());
        }
        if own.kind == b'g' {
            self.globals = all.clone();
        }
        let mut next = self.belonging(depth)?;
        let is = |key: &str, value: &str| {
            all.get(key.as_bytes())
                .is_some_and(|v| v == value.as_bytes())
        };
        if let Some(map) = all.get(b"GNU.sparse.map".as_slice()) {
            let of: Option<Vec<i128>> = map.split(|b| *b == b',').map(number).collect();
            next.sparse = Some(pairs(&of.ok_or_else(|| damaged("invalid header"))?));
        } else if all.contains_key(b"GNU.sparse.size".as_slice()) {
            let of = |wanted: &str| -> Result<Vec<i128>, Stop> {
                let these = lines.iter().filter(|(k, _)| *k == wanted.as_bytes());
                these
                    .map(|(_, v)| number(v))
                    .collect::<Option<_>>()
                    // (Python reads these after the member they belong to, and stops at the archive's end there.)
                    .ok_or(INVALID)
            };
            let (at, many) = (of("GNU.sparse.offset")?, of("GNU.sparse.numbytes")?);
            next.sparse = Some(at.into_iter().zip(many).collect());
        } else if is("GNU.sparse.major", "1") && is("GNU.sparse.minor", "0") {
            next.sparse = Some(self.sparse_table()?);
            next.data = self.source.at;
        }
        if own.kind != b'g' {
            next.told(&all)?;
            next.offset = own.offset;
            if all.contains_key(b"size".as_slice()) {
                self.offset = next.data;
                if next.holds_data() {
                    self.offset = next.data.saturating_add(blocks(next.size)?);
                }
            }
        }
        Ok(next)
    }

    // Returns: The parts kept that a sparse member's data starts with.
    fn sparse_table(&mut self) -> Result<Vec<(i128, i128)>, Stop> {
        let broken = || Stop::Raised(damaged("invalid header"));
        let mut held = self.source.read(BLOCK)?;
        let mut from = 0;
        let mut next = |all: &mut Self| loop {
            if let Some(n) = held[from..].iter().position(|b| *b == b'\n') {
                let line = number(&held[from..from + n]);
                from += n + 1;
                return line.ok_or_else(broken);
            }
            let more = all.source.read(BLOCK)?;
            if more.is_empty() {
                return Err(broken());
            }
            held.extend(more);
        };
        let many = next(self)?;
        let mut of = Vec::new();
        while (of.len() as i128) < many.saturating_mul(2) {
            of.push(next(self)?);
        }
        Ok(pairs(&of))
    }

    // Hands ``to`` the data of ``member`` in pieces, each with where it goes in the file.
    // Errors: tarfile.ReadError when the archive ends before it.
    pub fn data(
        &mut self,
        member: &Member,
        mut to: impl FnMut(u64, &[u8]) -> PyResult<()> + Send,
    ) -> PyResult<()> {
        self.source.seek(member.data)?;
        let whole = [(0, member.size)];
        for (at, size) in member.sparse.as_deref().unwrap_or(&whole) {
            let cut = || damaged("unexpected end of data");
            let (mut at, size) = match (u64::try_from(*at), u64::try_from(*size)) {
                (Ok(at), Ok(size)) => (at, size),
                _ => return Err(cut()),
            };
            let got = self.source.each(size, |piece| {
                to(at, piece)?;
                at += piece.len() as u64;
                Ok(())
            })?;
            if got != size {
                return Err(cut());
            }
        }
        Ok(())
    }
}

impl Member {
    // Returns: How long the file is made when its parts are placed, None when they are all of it.
    pub fn made_long(&self) -> Option<u64> {
        self.sparse.as_ref().and(u64::try_from(self.size).ok())
    }
}

fn pairs(of: &[i128]) -> Vec<(i128, i128)> {
    of.as_chunks::<2>()
        .0
        .iter()
        .map(|[a, b]| (*a, *b))
        .collect()
}

type Line<'h> = (&'h [u8], &'h [u8]);

// Returns: The keys and values in pax header ``held``, each a line "<its length> <key>=<value>\n".
fn pax_lines(held: &[u8]) -> Result<Vec<Line<'_>>, Stop> {
    let mut out = Vec::new();
    let mut rest = held;
    while rest.first().is_some_and(|b| *b != 0) {
        let many = rest.iter().take_while(|b| b.is_ascii_digit()).count();
        if !(1..=20).contains(&many) || rest.get(many) != Some(&b' ') {
            return Err(INVALID);
        }
        let long = number(&rest[..many])
            .and_then(|n| usize::try_from(n).ok())
            .filter(|n| *n >= 5 && *n <= rest.len())
            .ok_or(INVALID)?;
        let line = rest.get(many + 1..long - 1).unwrap_or_default();
        let is = line.iter().position(|b| *b == b'=').filter(|at| *at > 0);
        let (Some(is), b'\n') = (is, rest[long - 1]) else {
            return Err(INVALID);
        };
        out.push((&line[..is], &line[is + 1..]));
        rest = &rest[long..];
    }
    Ok(out)
}
