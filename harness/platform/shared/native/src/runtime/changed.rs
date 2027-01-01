// harness/platform/shared/native/src/runtime/changed.rs
// Purpose: The files of a change that git calls binary: a patch by file, whether such a file is mostly text, and the
//   search for keys through one that is not, a piece at a time.
// Used by: lib.rs (harness/runtime/changed.py, harness/review/blind.py).

use std::collections::HashSet;

use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::checks::deps::is_read;
use crate::checks::secrets::Scanner;
use crate::documents::file_kinds::named_text;
use crate::host::deliverables::{both, path_of};
use crate::py::Text;

// The least characters in a row that are looked at (harness.runtime.run_keys takes no shorter key).
const LEAST: usize = 8;
// The most of one run of text looked at at once, and how much of it is looked at again with what follows (as long as
// the longest key harness.runtime.run_keys takes, and some).
const MOST: usize = 64 * 1024;
const AGAIN: usize = 9 * 1024;
// The different finds kept of one file.
const MOST_FOUND: usize = 10_000;
// The shapes (harness/checks/secrets.py) that count here only with a digit in them, which a real key all but always has. A
// program keeps its words one after the other: "...sk--page-server-no-restart--..." is no key, nor is the
// "://user:password@" of its help.
const LOOSE: [&str; 3] = ["openai_key", "basic_auth_url", "generic_assignment"];
// What a private key itself is made of, and how far below its first line it may begin (an encrypted one says how first).
const KEY_LINE: usize = 40;
const KEY_WITHIN: usize = 6;

// One file's part of a patch.
struct Section<'a> {
    path: Vec<u8>,
    text: &'a [u8],
    // Whether git shows no line of it because it holds it for no text.
    binary: bool,
    // Its content before and after, as its "index" line names it ("" for none).
    ids: (&'a [u8], &'a [u8]),
}

// Returns: The path that "+++ " or "--- " line ``line`` names, None for no file.
fn named(line: &[u8]) -> Option<Vec<u8>> {
    let path = path_of(line.get(4..)?, "");
    let path = path.strip_prefix(b"a/").unwrap_or(&path);
    let path = path.strip_prefix(b"b/").unwrap_or(path);
    (path != b"/dev/null" && !path.is_empty()).then(|| path.to_vec())
}

fn section(text: &[u8]) -> Section<'_> {
    let (mut binary, mut ids) = (false, (&b""[..], &b""[..]));
    let (mut first, mut old, mut new) = (None, None, None);
    for line in text.split(|b| *b == b'\n') {
        if line.starts_with(b"@@") {
            break;
        } else if let Some(rest) = line.strip_prefix(b"diff --git ") {
            // (One path twice: git was told to find no renames. Of two that differ, the lines below say more.)
            let (a, b) = both(rest);
            first = Some((a == b, b.into_owned()));
        } else if let Some(rest) = line.strip_prefix(b"index ") {
            let both = rest.split(|b| *b == b' ').next().unwrap_or_default();
            if let Some(at) = crate::chars::find(both, b"..") {
                let id = |of: &'_ [u8]| of.iter().any(|b| *b != b'0');
                let (a, b) = (&both[..at], &both[at + 2..]);
                ids = (if id(a) { a } else { b"" }, if id(b) { b } else { b"" });
            }
        } else if line.starts_with(b"Binary files ") || line.starts_with(b"GIT binary patch") {
            binary = true;
        } else if line.starts_with(b"+++ ") {
            new = new.or_else(|| named(line));
        } else if line.starts_with(b"--- ") {
            old = old.or_else(|| named(line));
        }
    }
    let path = match first {
        Some((true, path)) => path,
        first => new.or(old).or(first.map(|f| f.1)).unwrap_or_default(),
    };
    Section {
        path,
        text,
        binary,
        ids,
    }
}

// Returns: ``patch`` by file, in order: every byte of it is in one of them.
// (Git ends a line at a line feed alone. What a file holds after a carriage return or the like is no start of another
// file: a reviewer would not be shown it.)
fn sections(patch: &[u8]) -> Vec<Section<'_>> {
    let start = b"\ndiff --git ";
    let mut cuts: Vec<usize> = memchr::memmem::find_iter(patch, start)
        .map(|i| i + 1)
        .collect();
    cuts.push(patch.len());
    let mut from = 0;
    let mut out = Vec::with_capacity(cuts.len());
    for at in cuts {
        if at > from {
            out.push(section(&patch[from..at]));
        }
        from = at;
    }
    out
}

// How much of a content is text: its characters that can be read, and all others (one that is there many times in a row,
// as what fills a file up is, counts once).
#[derive(Default)]
struct Measure {
    read: u64,
    other: u64,
    lines: usize,
    last: Option<u8>,
    // What is left of a character of several bytes: how many, and how many came.
    left: u8,
    came: u8,
}

impl Measure {
    fn odd(&mut self, byte: u8) {
        if self.last != Some(byte) {
            self.other += 1;
        }
        self.last = Some(byte);
    }

    fn add(&mut self, data: &[u8]) {
        for &b in data {
            if self.left > 0 {
                if b & 0xc0 == 0x80 {
                    self.left -= 1;
                    self.came += 1;
                    if self.left == 0 {
                        self.read += 1;
                        self.last = None;
                    }
                    continue;
                }
                self.other += u64::from(self.came);
                self.left = 0;
            }
            match b {
                b'\n' | b'\r' | b'\t' | 0x0c | b' '..=b'~' => {
                    self.read += 1;
                    self.lines += usize::from(b == b'\n');
                    self.last = None;
                }
                0xc2..=0xf4 => {
                    self.left = if b < 0xe0 {
                        1
                    } else if b < 0xf0 {
                        2
                    } else {
                        3
                    };
                    self.came = 1;
                }
                _ => self.odd(b),
            }
        }
    }

    // Returns: Whether most of it is text.
    fn is_text(&self) -> bool {
        self.read * 10 >= (self.read + self.other) * 7
    }
}

fn measured(data: &[u8]) -> Measure {
    let mut out = Measure::default();
    out.add(data);
    out
}

// Returns: ``data`` read as text of two or four bytes a character, as its first bytes or where its zeros are say; None for
//   what is none.
fn wide(data: &[u8]) -> Option<String> {
    let two = |of: &[u8], big: bool| {
        let each = of.as_chunks::<2>().0.iter();
        let each = each.map(|b| {
            if big {
                u16::from_be_bytes(*b)
            } else {
                u16::from_le_bytes(*b)
            }
        });
        char::decode_utf16(each)
            .map(|c| c.unwrap_or('\u{fffd}'))
            .collect()
    };
    let four = |of: &[u8], big: bool| {
        let each = of.as_chunks::<4>().0.iter();
        let each = each.map(|b| {
            if big {
                u32::from_be_bytes(*b)
            } else {
                u32::from_le_bytes(*b)
            }
        });
        each.map(|c| char::from_u32(c).unwrap_or('\u{fffd}'))
            .collect()
    };
    let text: String = match data {
        [0xff, 0xfe, 0, 0, rest @ ..] => four(rest, false),
        [0, 0, 0xfe, 0xff, rest @ ..] => four(rest, true),
        [0xff, 0xfe, rest @ ..] => two(rest, false),
        [0xfe, 0xff, rest @ ..] => two(rest, true),
        _ => {
            let pairs = data.as_chunks::<2>().0;
            let zero = |i: usize| pairs.iter().filter(|p| p[i] == 0).count() * 10;
            let (first, second, many) = (zero(0), zero(1), pairs.len() * 9);
            // (Where the zeros are in two or three pairs says nothing.)
            match (first >= many, second >= many) {
                _ if pairs.len() < 4 => return None,
                (false, true) => two(data, false),
                (true, false) => two(data, true),
                _ => return None,
            }
        }
    };
    Some(text)
}

// Endings of programs beside those documents/file_kinds.rs knows for text.
const PROGRAMS: [&str; 18] = [
    ".mts",
    ".cts",
    ".pyw",
    ".psm1",
    ".cmd",
    ".vbs",
    ".awk",
    ".tcl",
    ".ksh",
    ".csh",
    ".command",
    ".phtml",
    ".zig",
    ".nim",
    ".coffee",
    ".wsf",
    ".hta",
    ".applescript",
];

// Returns: Whether ``data``, the content of file ``path``, is shown whatever is in it: a file read for packages, a program,
//   or one that says by its name that it is text. (A program runs with any number of odd characters in a comment of it.)
fn is_shown(path: &str, data: &[u8]) -> bool {
    let low = path.to_lowercase();
    data.starts_with(b"#!")
        || named_text(path)
        || PROGRAMS.iter().any(|end| low.ends_with(end))
        || is_read(path)
}

// Endings of files that are also read as text of two bytes a character: by editors, browsers, PowerShell and Windows's
// own scripts, and some compilers. Every other program reads bytes, and a shell runs a file of any name.
#[rustfmt::skip]
const TWO_BYTES: [&str; 40] = [
    ".txt", ".text", ".md", ".markdown", ".rst", ".adoc", ".log", ".csv", ".tsv", ".tab", ".json", ".jsonl", ".ndjson",
    ".yaml", ".yml", ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".svg", ".sql", ".tex", ".bib", ".ps1",
    ".psm1", ".psd1", ".vbs", ".wsf", ".hta", ".reg", ".inf", ".cs", ".srt", ".strings", ".rc", ".po", ".applescript",
];

// Which stretches of a content are shown (stretches).
#[derive(Clone, Copy, PartialEq)]
enum Of {
    // Of one that is hardly text: those of 16 characters or more.
    Noise,
    // Of one that is text of two bytes a character: also those of four where a line begins in it. The letters of
    // Japanese have one byte in common, which can itself be read: such a stretch is none.
    TwoBytes,
    // Of one that calls itself that, and that a program would read byte by byte: all of four or more.
    Program,
}

// Returns: Whether three quarters of ``bytes`` are one and the same.
fn same(bytes: impl Iterator<Item = u8> + Clone) -> bool {
    // (What more than half are is left over when each is set off against another one.)
    let (mut most, mut left) = (0, 0usize);
    for b in bytes.clone() {
        if left == 0 {
            most = b;
        }
        left = if b == most { left + 1 } else { left - 1 };
    }
    let (of, all) = bytes.fold((0, 0), |(n, all), b| (n + usize::from(b == most), all + 1));
    of * 4 >= all * 3
}

// Returns: The stretches of ``data`` that can be read, as (from, to) in order.
fn stretches(data: &[u8], which: Of) -> Vec<(usize, usize)> {
    let mut out = vec![];
    let (mut from, mut many, mut at) = (0, 0, 0);
    let wide = which != Of::Noise;
    let mut end = |from: usize, to: usize, many: usize| {
        let of = &data[from..to];
        let half = |odd: usize| of.iter().skip(odd).step_by(2).copied();
        let counts = match which {
            Of::Noise => many >= 16,
            Of::Program => many >= 4,
            Of::TwoBytes => {
                (many >= 16 || (many >= 4 && of[..of.len() - 1].contains(&b'\n')))
                    && !same(half(0))
                    && !same(half(1))
            }
        };
        if counts {
            out.push((from, to));
        }
    };
    for part in data.utf8_chunks() {
        for c in part.valid().chars() {
            if c.is_control() && !"\n\r\t\x0c".contains(c) || wide && !c.is_ascii() {
                end(from, at, many);
                (from, many) = (at + c.len_utf8(), 0);
            } else {
                many += 1;
            }
            at += c.len_utf8();
        }
        if !part.invalid().is_empty() {
            end(from, at, many);
            at += part.invalid().len();
            (from, many) = (at, 0);
        }
    }
    end(from, at, many);
    out
}

// How long a program that is mostly no text may be and is still shown whole.
const WHOLE: usize = 1024 * 1024;
// What is shown of a longer one: this much of its beginning and of its end, each stretch of it that can be read, and each
// block of it of which more than half can be (so no program hides between single odd characters).
const ENDS: usize = 2048;
const BLOCK: usize = 256;

// Returns: What of ``data`` can be read, a line in the place of all that is left out.
fn outline(data: &[u8]) -> Vec<u8> {
    let mut shown = stretches(data, Of::Noise);
    shown.extend([(0, ENDS), (data.len() - ENDS, data.len())]);
    for (i, block) in data.chunks(BLOCK).enumerate() {
        let m = measured(block);
        if m.read >= 48 && m.read * 100 >= (m.read + m.other) * 55 {
            shown.push((i * BLOCK, i * BLOCK + block.len()));
        }
    }
    shown.sort_unstable();
    let (mut out, mut at) = (vec![], 0);
    for (from, to) in shown {
        // (A short piece between two is shown too: the line in its place would be as long.)
        if from > at + 80 {
            let left = from - at;
            out.extend_from_slice(
                format!("\n[Haskap leaves out {left} bytes here that are hardly text.]\n")
                    .as_bytes(),
            );
        } else if from > at {
            out.extend_from_slice(&data[at..from]);
        }
        if to > at {
            out.extend_from_slice(&data[from.max(at)..to]);
            at = to;
        }
    }
    out
}

// Returns: Content ``data`` of file ``path``, which git holds for no text, as the text it mostly is, and whether that is
//   something else than all of it byte by byte; None for what is no text and not shown all the same (is_shown).
fn as_text(path: &str, data: &[u8]) -> Option<(Vec<u8>, bool)> {
    // (What Python keeps of a program it has read: its first bytes are a number of two and a line end, and then a number
    // of 0 to 3. It is none to read, though the names and texts in a small one are most of it.)
    let python = matches!(data, [_, _, b'\r', b'\n', 0..=3, 0, 0, 0, ..]);
    if python && path.to_lowercase().ends_with(".pyc") {
        return None;
    }
    let read = wide(data).filter(|t| {
        let odd = t.matches('\u{fffd}').count() * 10;
        odd <= t.len() && measured(t.as_bytes()).is_text()
    });
    let (whole, shown) = (measured(data).is_text(), is_shown(path, data));
    if let Some(text) = read {
        // (A file that calls itself one of two bytes a character and is not: a shell runs what its bytes say. So they
        // are shown too where they say something, and alone where they say most of it; and of a file that a program
        // would read so, it is always said.)
        let low = path.to_lowercase();
        let program = data.starts_with(b"#!") || !TWO_BYTES.iter().any(|end| low.ends_with(end));
        let which = if program { Of::Program } else { Of::TwoBytes };
        let bytes = stretches(data, which);
        let read: usize = bytes.iter().map(|(from, to)| to - from).sum();
        if read * 2 <= data.len() || !(whole || shown) {
            let mut text = text.into_bytes();
            if program || !bytes.is_empty() {
                let (left, all) = (data.len() - read, data.len());
                let others = if bytes.is_empty() { "" } else { " The others:" };
                text.extend_from_slice(
                    format!(
                        "\n[Haskap read the same file byte by byte too, as most programs do. Of its {all} bytes, {left} \
                         say nothing so and are not shown.{others}]\n"
                    )
                    .as_bytes(),
                );
            }
            for (from, to) in bytes {
                text.extend_from_slice(data[from..to].trim_ascii());
                text.push(b'\n');
            }
            return Some((text, true));
        }
    }
    if whole {
        return Some((data.to_vec(), false));
    }
    if !shown {
        return None;
    }
    if data.len() > WHOLE && !is_read(path) {
        return Some((outline(data), true));
    }
    Some((data.to_vec(), false))
}

// Characters in a row that can be read, and the line they are in.
#[derive(Default)]
struct Run {
    text: Vec<u8>,
    line: usize,
}

// Looks for keys in a content given piece by piece, of any size: in every run of plain characters in it, of one byte each
// or of two (as Windows keeps text).
#[pyclass]
struct Look {
    scanner: Py<Scanner>,
    known: Vec<String>,
    threshold: f64,
    seen: Hunt,
}

#[derive(Default)]
struct Hunt {
    measure: Measure,
    line: usize,
    narrow: Run,
    wide: Run,
    // Whether the last character of ``wide`` still waits for its zero.
    waits: bool,
    // The first line of a private key, which is one only when a key follows: its line and text, and how many more
    // runs may pass.
    begun: Option<(usize, String, usize)>,
    // What was found, in order, and each once.
    found: Vec<(usize, String)>,
    had: HashSet<String>,
}

struct For<'a> {
    scanner: &'a Scanner,
    known: &'a [String],
    threshold: f64,
}

fn is_key_line(text: &str) -> bool {
    let of = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/' | b'=');
    text.len() >= KEY_LINE && text.bytes().take(KEY_LINE).all(of)
}

impl Hunt {
    fn keep(&mut self, line: usize, what: &str) {
        if self.found.len() < MOST_FOUND && self.had.insert(what.into()) {
            self.found.push((line, what.into()));
        }
    }

    // Looks through ``text``, which is in line ``line``.
    fn look(&mut self, of: &For, text: &[u8], line: usize) {
        let Ok(text) = std::str::from_utf8(text) else {
            return;
        };
        if let Some((at, first, left)) = self.begun.take() {
            if is_key_line(text.trim()) {
                self.keep(at, &first);
            } else if left > 1 {
                self.begun = Some((at, first, left - 1));
            }
        }
        for key in of.known.iter().filter(|k| text.contains(k.as_str())) {
            self.keep(line, key);
        }
        if of.scanner.shape(text, of.threshold).is_none() {
            return;
        }
        for (kind, shape) in &of.scanner.shapes {
            for m in shape.all(text) {
                let what = m.text(0);
                if kind == "private_key_block" {
                    // (Many a program has this line in it, to know a key by.)
                    let rest = text[m.span().1..].trim_start_matches(['\\', 'n', 'r']);
                    if is_key_line(rest) {
                        self.keep(line, what);
                    } else {
                        self.begun = Some((line, what.into(), KEY_WITHIN));
                    }
                } else if (!LOOSE.contains(&kind.as_str())
                    || what.bytes().any(|b| b.is_ascii_digit()))
                    && of.scanner.shape(what, of.threshold).is_some()
                {
                    self.keep(line, what);
                }
            }
        }
    }

    fn end_narrow(&mut self, of: &For) {
        if self.narrow.text.len() < LEAST {
            self.narrow.text.clear();
            return;
        }
        let run = std::mem::take(&mut self.narrow);
        self.look(of, &run.text, run.line);
        self.narrow.text = run.text;
        self.narrow.text.clear();
    }

    fn end_wide(&mut self, of: &For) {
        if self.wide.text.len() < LEAST {
            self.wide.text.clear();
            self.waits = false;
            return;
        }
        let mut run = std::mem::take(&mut self.wide);
        self.look(of, &run.text, run.line);
        if self.waits {
            // (Its last character may be the next text's first.)
            run.text.pop();
            self.look(of, &run.text, run.line);
        }
        self.waits = false;
        self.wide.text = run.text;
        self.wide.text.clear();
    }

    fn feed(&mut self, of: &For, data: &[u8]) {
        self.measure.add(data);
        for &b in data {
            let plain = matches!(b, b'\t' | b' '..=b'~');
            if plain {
                if self.narrow.text.is_empty() {
                    self.narrow.line = self.line;
                }
                self.narrow.text.push(b);
                if self.narrow.text.len() >= MOST {
                    let run = std::mem::take(&mut self.narrow);
                    self.look(of, &run.text, run.line);
                    self.narrow = Run {
                        text: run.text[MOST - AGAIN..].to_vec(),
                        line: run.line,
                    };
                }
            } else if !self.narrow.text.is_empty() {
                self.end_narrow(of);
            }
            if self.waits && b == 0 {
                self.waits = false;
                if self.wide.text.len() >= MOST {
                    let run = std::mem::take(&mut self.wide);
                    self.look(of, &run.text, run.line);
                    self.wide = Run {
                        text: run.text[MOST - AGAIN..].to_vec(),
                        line: run.line,
                    };
                }
            } else {
                if (self.waits || !plain) && !self.wide.text.is_empty() {
                    self.end_wide(of);
                }
                if plain {
                    if self.wide.text.is_empty() {
                        self.wide.line = self.line;
                    }
                    self.wide.text.push(b);
                    self.waits = true;
                }
            }
            self.line += usize::from(b == b'\n');
        }
    }
}

#[pymethods]
impl Look {
    #[new]
    fn new(scanner: Py<Scanner>, known: Vec<String>, threshold: f64) -> Look {
        let known = known.into_iter().filter(|k| !k.is_empty()).collect();
        Look {
            scanner,
            known,
            threshold,
            seen: Hunt {
                line: 1,
                ..Hunt::default()
            },
        }
    }

    fn feed(&mut self, py: Python<'_>, data: &Bound<'_, PyBytes>) {
        let data = data.as_bytes();
        let of = For {
            scanner: self.scanner.get(),
            known: &self.known,
            threshold: self.threshold,
        };
        let seen = &mut self.seen;
        py.detach(|| seen.feed(&of, data));
    }

    // Returns: (what was found, [(line, the key itself)], each once; whether there was more than is kept; how many lines
    //   the content has; whether most of it is text).
    fn end(&mut self) -> (Vec<(usize, String)>, bool, usize, bool) {
        let of = For {
            scanner: self.scanner.get(),
            known: &self.known,
            threshold: self.threshold,
        };
        self.seen.end_narrow(&of);
        self.seen.end_wide(&of);
        let found = std::mem::take(&mut self.seen.found);
        let full = found.len() >= MOST_FOUND;
        let measure = &self.seen.measure;
        (found, full, measure.lines, measure.is_text())
    }
}

#[pymodule(name = "changed")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Look;

    // Returns: Git patch ``patch`` by file, in order and whole: [(path, "" where none can be told; its part of the patch;
    //   whether git shows none of its lines, as it holds it for no text; the ids of its content before and after as the
    //   patch has them, "" for none)].
    #[pyfunction]
    fn sections(py: Python<'_>, patch: Text) -> Vec<(Text, Text, bool, Text, Text)> {
        py.detach(|| {
            let each = super::sections(patch.as_ref()).into_iter();
            each.map(|s| {
                let (old, new) = s.ids;
                let text = |t: &[u8]| Text::part(t);
                (text(&s.path), text(s.text), s.binary, text(old), text(new))
            })
            .collect()
        })
    }

    #[pyfunction]
    fn as_text<'py>(
        py: Python<'py>,
        path: &str,
        data: &Bound<'py, PyBytes>,
    ) -> Option<(Bound<'py, PyBytes>, bool)> {
        let data = data.as_bytes();
        let (text, other) = py.detach(|| super::as_text(path, data))?;
        Some((PyBytes::new(py, &text), other))
    }

    // Returns: Whether the changed lines of file ``path`` are read for packages.
    #[pyfunction]
    fn names_packages(path: &str) -> bool {
        is_read(path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_patch_is_cut_by_file_and_nothing_is_lost() {
        let patch = "diff --git a/x y b/x y\nindex 0000000..1a2b3c4\nBinary files /dev/null and b/x y differ\n\
                     diff --git a/e b/e\nnew file mode 100644\nindex 0000000..e69de29\n\
                     diff --git \"a/q\\\"\" \"b/q\\\"\"\n--- \"a/q\\\"\"\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\rdiff --git a/n b/n\n";
        let got = sections(patch.as_bytes());
        let paths: Vec<_> = got.iter().map(|s| s.path.as_slice()).collect();
        assert_eq!(paths, [&b"x y"[..], b"e", b"q\""]);
        assert!(got[0].binary && !got[1].binary && !got[2].binary);
        assert_eq!(got[0].ids, (&b""[..], &b"1a2b3c4"[..]));
        let all: Vec<u8> = got.iter().flat_map(|s| s.text).copied().collect();
        assert_eq!(all, patch.as_bytes());
        let plain = sections(b"--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n");
        assert_eq!(plain[0].path, b"x.py");
        assert!(sections(b"").is_empty());
    }

    #[test]
    fn a_key_is_found_in_what_is_no_text() {
        let shapes = [
            ("id", r"\bAKIA[0-9A-Z]{16}\b"),
            ("openai_key", r"\bsk-[0-9A-Za-z_\-]{32,}\b"),
            ("private_key_block", r"-----BEGIN PRIVATE KEY-----"),
        ];
        let shapes = shapes.map(|(k, s)| (k.into(), s.into())).to_vec();
        let scanner = Scanner::new(shapes, "example").unwrap();
        let known = ["person's own key".to_string()];
        let found = |data: &[u8], size: usize| {
            let of = For {
                scanner: &scanner,
                known: &known,
                threshold: 4.0,
            };
            let mut hunt = Hunt {
                line: 1,
                ..Hunt::default()
            };
            data.chunks(size).for_each(|d| hunt.feed(&of, d));
            hunt.end_narrow(&of);
            hunt.end_wide(&of);
            hunt.found
        };
        let key = "AKIAABCDEFGHIJKLMNOP";
        let pem = "-----BEGIN PRIVATE KEY-----";
        let body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj";
        let two = |t: &str| t.bytes().flat_map(|b| [b, 0]).collect::<Vec<u8>>();
        let long = "x".repeat(MOST - 9);
        for size in [1, 7, 1 << 20] {
            let one = |data: &[u8]| {
                let got = found(data, size);
                got.into_iter().map(|f| f.1).collect::<Vec<_>>()
            };
            assert_eq!(
                found(format!("\0\n\u{1}{key}\0{key}\n").as_bytes(), size),
                [(2, key.into())]
            );
            assert_eq!(one(&[&[1, 0], &two(key)[..], b"q\x01"].concat()), [key]);
            assert_eq!(one(&[&[0], &two(key)[..], &[1]].concat()), [key]);
            assert_eq!(one(format!("{long} {key}\0").as_bytes()), [key]);
            assert_eq!(one(&two(&format!("{long} {key}"))), [key]);
            assert_eq!(one(b"\0the person's own key\0"), ["person's own key"]);
            assert_eq!(one(format!("\0{pem}\n{body}\n").as_bytes()), [pem]);
            assert_eq!(
                one(format!("\0{pem}\nProc-Type: 4\n{body}\n").as_bytes()),
                [pem]
            );
            assert!(
                one(format!("\0{pem}\0-----END PRIVATE KEY-----\0some words\0").as_bytes())
                    .is_empty()
            );
            assert!(
                one(b"\0disk-page-server-no-restart-sk-page-server-no-subreaper--resources\0")
                    .is_empty()
            );
        }
    }

    #[test]
    fn a_file_is_text_by_what_most_of_it_is() {
        let of =
            |d: &[u8]| as_text("a.txt", d).map(|(t, _)| String::from_utf8_lossy(&t).into_owned());
        assert_eq!(
            of(b"// \0\0\0\0\0\0\nrun()"),
            Some("// \0\0\0\0\0\0\nrun()".into())
        );
        assert_eq!(of(b"\xff\xfeh\0i\0\n\0"), Some("hi\n".into()));
        assert_eq!(of(b"h\0i\0 \0y\0o\0u\0"), Some("hi you".into()));
        assert_eq!(of(b"\0h\0i\0 \0y\0o\0u"), Some("hi you".into()));
        // (It says it has two bytes a character, and has not.)
        let lie = b"\xff\xfe\nimport os\nos.system('x')\n";
        assert!(as_text("a.dat", lie).is_some_and(|(t, other)| t == lie && !other));
        let png: Vec<u8> = (0..4000u32)
            .map(|i| (i.wrapping_mul(2_654_435_761) >> 13) as u8)
            .collect();
        assert_eq!(as_text("a.png", &png), None);
        for name in ["a.JS", "b/run.ps1", "x.mts", "Makefile", "requirements.txt"] {
            assert_eq!(as_text(name, &png), Some((png.clone(), false)), "{name}");
        }
        assert!(as_text("run", &[b"#!/bin/sh\n", &png[..]].concat()).is_some());
        let text = |name: &str, d: &[u8]| {
            as_text(name, d).map(|(t, _)| String::from_utf8_lossy(&t).into_owned())
        };
        // (A script that says it has two bytes a character: read so, its lines would be letters of no language.)
        let sh = [&b"\xff\xfe\n"[..], &[1, 2].repeat(900), b"\nrm -rf x\n"].concat();
        assert!(text("a.sh", &sh).is_some_and(|t| t.ends_with("The others:]\nrm -rf x\n")));
        // (One that is as it says is shown as its text alone.)
        for said in [
            "\u{feff}\u{4f60}\u{597d}\u{ff0c}\u{4e16}\u{754c}\n\u{4ee5}\u{4e0a}\u{3002}\n",
            "\u{feff}\u{3053}\u{308c}\u{306f}\u{65e5}\u{672c}\u{8a9e}\u{306e}\u{305f}\u{3081}\u{306e}\u{3082}\u{306e}\u{3067}\u{3059}\n",
            "\u{feff}\u{41f}\u{440}\u{438}\u{432}\u{435}\u{442}\n\u{43c}\u{438}\u{440}\n",
        ] {
            for bytes in [u16::to_le_bytes, u16::to_be_bytes] {
                let d: Vec<u8> = said.encode_utf16().flat_map(bytes).collect();
                assert_eq!(text("a.md", &d).as_deref(), said.strip_prefix('\u{feff}'));
                // (A program would read its bytes: it is always said that they say something else.)
                for name in ["a.sh", "start"] {
                    let got = text(name, &d).unwrap_or_default();
                    assert!(
                        got.starts_with(&said[3..]) && got.contains("byte by byte too"),
                        "{got}"
                    );
                }
            }
        }
        let sh = [
            &b"\xff\xfe"[..],
            &[
                b"\x01\x02N;touch PWND;:\x01\x02".repeat(3),
                [1, 2].repeat(60),
            ]
            .concat(),
        ]
        .concat();
        let got = text("a.sh", &sh).unwrap_or_default();
        assert!(
            got.contains(" bytes, 134 say nothing so")
                && got.matches("\nN;touch PWND;:").count() == 3,
            "{got}"
        );
        let pyc = b"\xcb\x0d\r\n\0\0\0\0 a_name another_name and some words of it";
        assert_eq!(as_text("a.cpython-312.pyc", pyc), None);
        assert!(as_text("a.dat", pyc).is_some());
        // (One that only begins so, with another number behind it, is a program of that name.)
        assert!(as_text("a.pyc", &[b"#!\r\nrun\n", &png[..]].concat()).is_some());
    }

    #[test]
    fn of_a_long_program_that_is_no_text_what_can_be_read_is_shown() {
        // (Bytes in no order: a few stretches of 16 that can be read are in them by chance.)
        let mut seed = 7u64;
        let mut noise: Vec<u8> = vec![];
        while noise.len() < 3 << 20 {
            seed = seed
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            noise.extend((seed >> 24).to_le_bytes().iter().take(5));
        }
        let lines = |d: &[u8]| d.iter().filter(|b| **b == b'\n').count();
        let (shown, other) = as_text("a.ts", &noise).expect("a program's ending");
        assert!(
            other && lines(&noise) > 9000 && lines(&shown) < 200,
            "{}",
            lines(&shown)
        );
        let more = b"/*\x01*/a=1;".repeat(60);
        let at = noise.len() / 2;
        let hidden = [
            &noise[..at],
            b"\neval(fetch_it())\n",
            &noise[..at],
            &more,
            &noise[at..],
        ]
        .concat();
        let (shown, _) = as_text("a.ts", &hidden).expect("a program's ending");
        let shown = String::from_utf8_lossy(&shown);
        assert!(shown.contains("\neval(fetch_it())\n") && shown.matches("a=1;").count() >= 58);
        assert!(shown.contains("bytes here that are hardly text.]\n"));
        // (A file of packages is read whole.)
        assert_eq!(
            as_text("requirements.txt", &noise),
            Some((noise.clone(), false))
        );
    }
}
