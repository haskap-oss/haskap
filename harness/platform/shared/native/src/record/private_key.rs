// harness/platform/shared/native/src/record/private_key.rs
// Purpose: Finds a private key in a text, also a part of one: a key whose first or last lines were cut off, or one that
//   came a line or a piece at a time. Where it begins or ends, its armour says; how far it goes from there, what a key's own
//   lines look like. A key is one in PEM's armour (also PGP's), or the private lines of a PuTTY key file.
// Used by: record/redaction.rs, haskap_agents/actions.rs, entries/signals.rs.

use std::ops::Range;
use std::sync::LazyLock;

use indexmap::IndexMap;
use memchr::memmem::Finder;
use serde_json::Value;

use crate::chars;

// What stands in for a key.
pub const MARK: &str = "[redacted private_key_block]";
// How far after its first line a key may end: 256 KiB is far past any key a person pastes.
pub const MOST: usize = 256 * 1024;
// Letters in a row are a key's where there are so many, with both small and capital ones and a number; or so many without.
const LEAST: usize = 16;
const SURE: usize = 40;
// How many characters a line of a key has.
const WIDTHS: [usize; 3] = [64, 70, 76];

static ARMOUR: LazyLock<Finder> = LazyLock::new(|| Finder::new("PRIVATE KEY"));
static MARKED: LazyLock<Finder> = LazyLock::new(|| Finder::new(MARK));
// What a key file of PuTTY's (.ppk) says before its private lines and after them.
static PUTTY: LazyLock<[(Kind, Finder); 2]> = LazyLock::new(|| {
    [
        (Kind::Begins, Finder::new("Private-Lines:")),
        (Kind::Ends, Finder::new("Private-MAC:")),
    ]
});

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Begins,
    Ends,
    // What was put in the place of a key, or of a part of it.
    Gone,
}

struct Sign {
    kind: Kind,
    at: Range<usize>,
}

// Returns: Whether ``text`` says anywhere that a private key is in it, or was.
pub fn is_named(text: &[u8]) -> bool {
    ARMOUR.find(text).is_some()
        || MARKED.find(text).is_some()
        || PUTTY.iter().any(|(_, said)| said.find(text).is_some())
}

// Returns: The words of a PuTTY key file at ``at`` of ``text``, ``long`` letters that are of ``kind``, with the number after them:
//   of how many lines, or that the lines are checked by. None where no number of lines is there.
fn putty(text: &[u8], kind: Kind, at: usize, long: usize) -> Option<Sign> {
    let after = &text[at + long..];
    let space = usize::from(after.first() == Some(&b' '));
    let number = after[space..].iter();
    let number = number.take_while(|c| c.is_ascii_hexdigit()).count();
    (kind == Kind::Ends || number > 0).then(|| Sign {
        kind,
        at: at..at + long + space + number,
    })
}

// Returns: The line of armour around the "PRIVATE KEY" at ``at`` of ``text`` ("-----BEGIN RSA PRIVATE KEY-----"), None where it
//   is not in one.
fn sign(text: &[u8], at: usize) -> Option<Sign> {
    let dashes =
        |text: &mut dyn Iterator<Item = &u8>| text.take(5).take_while(|c| **c == b'-').count();
    let mut end = at + "PRIVATE KEY".len();
    if text[end..].starts_with(b" BLOCK") {
        end += " BLOCK".len();
    }
    end += usize::from(text.get(end) == Some(&b' '));
    let after = dashes(&mut text[end..].iter());
    let is_word = |c: &&u8| c.is_ascii_uppercase() || c.is_ascii_digit() || **c == b' ';
    let words = text[..at]
        .iter()
        .rev()
        .take(200)
        .take_while(is_word)
        .count();
    let words = at - words;
    let first = words + text[words..at].iter().take_while(|c| **c == b' ').count();
    let kind = if text[first..at].starts_with(b"BEGIN ") {
        Kind::Begins
    } else if text[first..at].starts_with(b"END ") {
        Kind::Ends
    } else {
        return None;
    };
    let before = dashes(&mut text[..words].iter().rev());
    (before >= 4 && after >= 4 && first - words < 2).then(|| Sign {
        kind,
        at: words - before..end + after,
    })
}

// Returns: Every line of armour in ``text``, and every place a key was taken out of, in order.
fn signs(text: &[u8]) -> Vec<Sign> {
    let mut all: Vec<_> = ARMOUR
        .find_iter(text)
        .filter_map(|at| sign(text, at))
        .collect();
    for (kind, said) in &*PUTTY {
        let long = said.needle().len();
        let found = said.find_iter(text);
        all.extend(found.filter_map(|at| putty(text, *kind, at, long)));
    }
    all.extend(MARKED.find_iter(text).map(|at| Sign {
        kind: Kind::Gone,
        at: at..at + MARK.len(),
    }));
    all.sort_by_key(|s| s.at.start);
    all
}

fn is_key(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'+' | b'/' | b'=')
}

// Returns: Whether ``c`` may stand between two lines of a key: a space, what quotes or numbers a line, or a mark of a patch.
fn is_between(c: u8) -> bool {
    c.is_ascii_whitespace() || b"\\\"'`,[]|>:-#*;".contains(&c)
}

// Returns: Whether the letters in a row ``run`` look like a line of a key.
fn is_line(run: &[u8]) -> bool {
    run.len() >= LEAST
        && run.iter().any(u8::is_ascii_lowercase)
        && run.iter().any(u8::is_ascii_uppercase)
        && (run.len() >= SURE || run.iter().any(u8::is_ascii_digit))
}

// Returns: Whether ``run`` is what may stand between two lines of a key: a line's number, a line's end written as one, or what
//   an encrypted key says first ("Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,0A1B...").
fn is_other(run: &[u8]) -> bool {
    const SAID: [&[u8]; 13] = [
        b"n",
        b"r",
        b"Proc",
        b"Type",
        b"ENCRYPTED",
        b"DEK",
        b"Info",
        b"AES",
        b"DES",
        b"EDE3",
        b"CBC",
        b"Version",
        b"Comment",
    ];
    SAID.contains(&run)
        || run.len() < 8 && run.iter().all(u8::is_ascii_digit)
        || run.len() >= LEAST
            && run
                .iter()
                .all(|c| c.is_ascii_digit() || (b'A'..=b'F').contains(c))
}

// Returns: Whether the letters in a row at ``at`` of ``text`` are only a patch's mark of a new line ("+").
fn is_added(text: &[u8], at: usize, run: &[u8]) -> bool {
    run == b"+" && (at == 0 || text[at - 1] == b'\n')
}

// Returns: Where the lines of a key that go on from ``from`` of ``text`` end; ``from`` where none do.
fn onward(text: &[u8], from: usize) -> usize {
    let (mut at, mut end) = (from, from);
    loop {
        at += text[at..].iter().take_while(|c| is_between(**c)).count();
        let run = text[at..].iter().take_while(|c| is_key(**c)).count();
        let run = &text[at..at + run];
        let is_added = is_added(text, at, run);
        at += run.len();
        if is_line(run) || end > from && run.len() > 1 && run.ends_with(b"=") {
            end = at;
        } else if run.is_empty() || !(is_added || is_other(run)) {
            return end;
        }
    }
}

// Returns: Whether ``run`` is a word as any text has it ("done", "Output", "PEM").
fn is_word(run: &[u8]) -> bool {
    let rest = run.get(1..).unwrap_or_default();
    run.iter().all(u8::is_ascii_alphabetic)
        && (rest.iter().all(u8::is_ascii_lowercase) || run.iter().all(u8::is_ascii_uppercase))
}

// Returns: Where the lines of a key that lead up to ``to`` of ``text`` begin, not before ``floor``; ``to`` where none do. What is
//   left of the first may be short, where the text begins in the middle of it, and so may the last, where ``ends`` says that the
//   key's own end is at ``to``.
fn back(text: &[u8], floor: usize, to: usize, ends: bool) -> usize {
    let (mut at, mut start, mut short) = (to, to, None);
    loop {
        at -= text[floor..at]
            .iter()
            .rev()
            .take_while(|c| is_between(**c))
            .count();
        let run = text[floor..at]
            .iter()
            .rev()
            .take_while(|c| is_key(**c))
            .count();
        let run = &text[at - run..at];
        at -= run.len();
        if is_line(run) {
            (start, short) = (at, None);
            continue;
        }
        if run.is_empty() && at == 0 {
            return short.unwrap_or(start);
        }
        if is_added(text, at, run) || !run.is_empty() && is_other(run) {
            continue;
        }
        let may_be_cut = ends || start < to;
        if at == 0 && may_be_cut && (2..=WIDTHS[2]).contains(&run.len()) && !is_word(run) {
            let after = &text[run.len()..];
            if [b"\n", b"\r", b"\\"]
                .iter()
                .any(|end| after.starts_with(*end))
            {
                return 0;
            }
        }
        // (One short line, before all others.)
        if !ends || start < to || short.is_some() || run.len() < 2 {
            return start;
        }
        // (With no other line before it, a word is no part of a key.)
        short = Some(if is_word(run) { start } else { at });
    }
}

// Returns: Where in ``text`` a private key is, or a part of one. One that begins and does not end goes on to the text's end, as a
//   text that was cut there has it.
fn places(text: &[u8]) -> Vec<Range<usize>> {
    let signs = signs(text);
    let mut out: Vec<Range<usize>> = Vec::new();
    let (mut floor, mut ending) = (0, 0);
    for (i, s) in signs.iter().enumerate() {
        if s.at.start < floor {
            continue;
        }
        let place = match s.kind {
            Kind::Begins => {
                ending = ending.max(i);
                while signs.get(ending).is_some_and(|s| s.kind != Kind::Ends) {
                    ending += 1;
                }
                let left = text.len() - s.at.end;
                match signs.get(ending) {
                    Some(end) if end.at.start - s.at.end <= MOST => s.at.start..end.at.end,
                    _ if left <= MOST => {
                        s.at.start..text.len() - usize::from(left > 0 && text.ends_with(b"\n"))
                    }
                    _ => s.at.start..onward(text, s.at.end),
                }
            }
            // (Nothing of a key is before it: it is only spoken of.)
            Kind::Ends => match back(text, floor, s.at.start, true) {
                start if start == s.at.start => continue,
                start => start..s.at.end,
            },
            // (Whoever took it out may have seen a line of it alone.)
            Kind::Gone => match back(text, floor, s.at.start, false)..onward(text, s.at.end) {
                place if place == s.at => continue,
                place => place,
            },
        };
        floor = place.end;
        out.push(place);
    }
    out
}

// Returns: ``text`` with MARK in the place of each private key and each part of one, and how many there were; None where there is
//   none.
pub fn without(text: &[u8]) -> Option<(Vec<u8>, usize)> {
    if !is_named(text) {
        return None;
    }
    let places = places(text);
    if places.is_empty() {
        return None;
    }
    let (mut out, mut at) = (Vec::with_capacity(text.len()), 0);
    for place in &places {
        out.extend_from_slice(&text[at..place.start]);
        out.extend_from_slice(MARK.as_bytes());
        at = place.end;
    }
    out.extend_from_slice(&text[at..]);
    Some((out, places.len()))
}

// Returns: Of ``pieces``, which follow each other (the lines of an output, what a step said one after the other; each as it is now,
//   cleaned for itself, and as it was), each that holds a part of a key that another of them began or ends, with MARK in its
//   place: (which, what it is now).
pub fn over(pieces: &[(&[u8], &[u8])]) -> Vec<(usize, Vec<u8>)> {
    if !pieces.iter().any(|(_, was)| is_named(was)) {
        return Vec::new();
    }
    let now: Vec<&[u8]> = pieces.iter().map(|(now, _)| *now).collect();
    let text = now.join(&b'\n');
    // Where the parts are that go beyond the piece their sign is in, in order.
    let (mut places, mut at): (Vec<Range<usize>>, _) = (Vec::new(), 0);
    for (now, was) in pieces {
        let (signs, mine) = (signs(was), signs(now));
        if let (Some(first), Some(last), Some(from), Some(to)) =
            (signs.first(), signs.last(), mine.first(), mine.last())
        {
            let floor = places.last().map_or(0, |p| p.end);
            let (from, to) = (at + from.at.start, at + to.at.end);
            if first.kind != Kind::Begins && from >= floor {
                places.push(back(&text, floor, from, first.kind == Kind::Ends)..from);
            }
            if last.kind != Kind::Ends && to >= floor {
                places.push(to..onward(&text, to));
            }
        }
        at += now.len() + 1;
    }
    let mut out = Vec::new();
    let mut places = places.into_iter().filter(|p| !p.is_empty()).peekable();
    at = 0;
    for (i, piece) in now.iter().enumerate() {
        let end = at + piece.len();
        let (mut new, mut done) = (Vec::new(), at);
        while let Some(place) = places.peek().filter(|p| p.start < end) {
            let (from, to) = (place.start.max(at), place.end.min(end));
            // (What is only between its lines stays.)
            if text[from.min(to)..to].iter().any(|c| is_key(*c)) {
                new.extend_from_slice(&text[done..from]);
                new.extend_from_slice(MARK.as_bytes());
                done = to;
            }
            if place.end > end {
                break;
            }
            places.next();
        }
        if done > at {
            new.extend_from_slice(&text[done..end]);
            out.push((i, new));
        }
        at = end + 1;
    }
    out
}

// Returns: Whether ``text``, the end of a longer one, begins with lines of a key, which its first line, before them, would say.
pub fn may_be_amid(text: &[u8]) -> bool {
    onward(text, 0) > 0
}

// Returns: How many of ``lines``, a part of a file without what is before it, are the middle of a key as far as can be told: two or
//   more from the first on, each as wide as a key's and nothing else in them, and the shorter one that a key ends with.
pub fn amid(lines: &[&[u8]]) -> usize {
    let width = lines.first().map_or(0, |line| chars::strip(line).len());
    if !WIDTHS.contains(&width) {
        return 0;
    }
    let is_amid = |line: &&&[u8]| {
        let line = chars::strip(line);
        line.len() == width && is_line(line) && line.iter().all(|c| is_key(*c))
    };
    let ends = |line: &&[u8]| {
        let line = chars::strip(line);
        !line.is_empty() && line.len() < width && line.iter().all(|c| is_key(*c)) && !is_word(line)
    };
    match lines.iter().take_while(is_amid).count() {
        0 | 1 => 0,
        n => n + usize::from(lines.get(n).is_some_and(ends)),
    }
}

// Returns: For each line of ``text`` whether it is a private key's.
pub fn lines(text: &[u8]) -> Vec<bool> {
    if !is_named(text) {
        return Vec::new();
    }
    let places = places(text);
    let (begin, mut next) = (text.as_ptr() as usize, 0);
    chars::lines(text)
        .map(|line| {
            let at = line.as_ptr() as usize - begin;
            while places.get(next).is_some_and(|p| p.end <= at) {
                next += 1;
            }
            places.get(next).is_some_and(|p| p.start < at + line.len())
        })
        .collect()
}

// Takes out of the texts in ``v``, each of them cleaned for itself, what of a private key goes on from one to the next: in a list
//   of texts, and, in a list of objects, in what each of them has under one name, those of one step for themselves.
//   ``was``: what ``v`` was before.
pub fn tie(v: &mut Value, was: &Value) {
    match (v, was) {
        (Value::Object(all), Value::Object(was)) => {
            all.values_mut()
                .zip(was.values())
                .for_each(|(v, was)| tie(v, was));
        }
        (Value::Array(all), Value::Array(was)) => {
            all.iter_mut().zip(was).for_each(|(v, was)| tie(v, was));
            // (Which object, and which of its fields.)
            let mut rows: IndexMap<(&str, &str), Vec<(usize, usize)>> = IndexMap::new();
            for (i, x) in was.iter().enumerate() {
                if x.is_string() {
                    rows.entry(Default::default()).or_default().push((i, 0));
                } else if let Value::Object(x) = x {
                    let step = x.get("step").and_then(Value::as_str).unwrap_or_default();
                    for (n, (k, _)) in x.iter().enumerate().filter(|(_, (_, v))| v.is_string()) {
                        rows.entry((k, step)).or_default().push((i, n));
                    }
                }
            }
            let text = |of: &Value, n: usize| match of {
                Value::Object(x) => x.values().nth(n).and_then(Value::as_str).map(String::from),
                x => x.as_str().map(String::from),
            };
            for at in rows.values() {
                let texts = at
                    .iter()
                    .map(|(i, n)| (text(&all[*i], *n), text(&was[*i], *n)));
                let texts: Vec<_> = texts
                    .map(|(now, was)| (now.unwrap_or_default(), was.unwrap_or_default()))
                    .collect();
                let texts: Vec<_> = texts
                    .iter()
                    .map(|(now, was)| (now.as_bytes(), was.as_bytes()))
                    .collect();
                for (k, new) in over(&texts) {
                    let new = Value::String(String::from_utf8_lossy(&new).into_owned());
                    match &mut all[at[k].0] {
                        Value::Object(x) => {
                            if let Some(v) = x.values_mut().nth(at[k].1) {
                                *v = new;
                            }
                        }
                        x => *x = new,
                    }
                }
            }
        }
        _ => {}
    }
}
