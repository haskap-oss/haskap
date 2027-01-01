// harness/platform/shared/native/src/record/private_key.rs
// Purpose: Finds a private key in a text, also a part of one: a key whose first or last lines were cut off, or one that
//   came a line or a piece at a time. Where it begins or ends, its armour says; how far it goes from there, what a key's own
//   lines look like. A key is one in PEM's armour (also PGP's), or the private lines of a PuTTY key file.
// Used by: record/redaction.rs, haskap_agents/actions.rs, entries/signals.rs.

use std::borrow::Cow;
use std::ops::Range;
use std::sync::LazyLock;

use memchr::memmem::Finder;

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
        || cut_sign(text).is_some()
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
    if all.first().is_none_or(|s| s.at.start > 0) {
        let cut = cut_sign(text);
        all.extend(cut.filter(|cut| all.first().is_none_or(|s| s.at.start >= cut.at.end)));
        all.sort_by_key(|s| s.at.start);
    }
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

// Returns: Whether ``run`` is as long as a key's lines are and looks like one of them, and not like a file's path.
fn is_wide(run: &[u8]) -> bool {
    run.len() >= SURE
        && is_line(run)
        && run.iter().filter(|c| **c == b'/').count() <= run.len() / 12
}

// Returns: Whether ``line`` is one that a key's armour is followed by before its lines ("Comment: made by me").
fn is_header(line: &[u8]) -> bool {
    const NAMES: [&[u8]; 7] = [
        b"Proc-Type:",
        b"DEK-Info:",
        b"Version:",
        b"Comment:",
        b"Hash:",
        b"Charset:",
        b"MessageID:",
    ];
    let from = line.iter().take_while(|c| !c.is_ascii_alphabetic()).count();
    NAMES.iter().any(|name| line[from..].starts_with(name))
}

// Returns: ``line`` without what colours it in a terminal.
fn plain(line: &[u8]) -> Cow<'_, [u8]> {
    if memchr::memchr(0x1b, line).is_none() {
        return line.into();
    }
    let (mut out, mut at) = (Vec::with_capacity(line.len()), 0);
    while at < line.len() {
        if line[at..].starts_with(b"\x1b[") {
            let of = line[at + 2..].iter();
            at += 3 + of.take_while(|c| !(b'@'..=b'~').contains(c)).count();
        } else {
            out.push(line[at]);
            at += 1;
        }
    }
    out.into()
}

// Returns: What stands before ``at`` in its line of ``text``: what a program puts before each line it passes on, so nothing long.
fn prefix(text: &[u8], at: usize) -> Cow<'_, [u8]> {
    let from = at.saturating_sub(200);
    plain(&text[memchr::memrchr2(b'\n', b'\r', &text[from..at]).map_or(from, |i| from + i + 1)..at])
}

// Returns: ``line`` without ``prefix``, any number in it (a time, a line's) as good as any other; None where it is not there.
fn without_prefix<'a>(line: &'a [u8], prefix: &[u8]) -> Option<&'a [u8]> {
    let (mut line, mut prefix) = (line, prefix);
    let digits = |of: &[u8]| of.iter().take_while(|c| c.is_ascii_digit()).count();
    // (A number that takes less room has blanks before it.)
    let blanks = |of: &[u8]| of.iter().take_while(|c| **c == b' ').count();
    while let Some(c) = prefix.first() {
        let (a, b) = match c {
            b' ' => (blanks(prefix), blanks(line)),
            c if c.is_ascii_digit() => (digits(prefix), digits(line)),
            c => (1, usize::from(line.first() == Some(c))),
        };
        if b == 0 && !(*c == b' ' && a < prefix.len()) {
            return None;
        }
        (prefix, line) = (&prefix[a..], &line[b..]);
    }
    Some(line)
}

// What a line is that stands where a key's may.
#[derive(PartialEq)]
enum Line {
    Key,
    // Its last one, which is shorter, or what it is checked by.
    Last,
    // Nothing, or what is said of the key before its lines.
    Empty,
    Other,
}

// Returns: What ``line`` is, where the key's other lines have ``prefix`` before them. ``went``: whether one of them was there.
fn judged(line: &[u8], prefix: &[u8], went: bool) -> Line {
    let line = plain(line);
    let own = without_prefix(&line, prefix).unwrap_or(&line);
    let own = own.trim_ascii();
    if own.is_empty() || is_header(own) {
        return Line::Empty;
    }
    let mut runs = own.split(|c| !is_key(*c)).filter(|run| !run.is_empty());
    if runs.clone().any(is_wide) {
        return Line::Key;
    }
    let (first, more) = (runs.next().unwrap_or_default(), runs.next().is_some());
    let only = !more && first.len() > 1 && !is_word(first) && !is_other(first);
    // (In quotes, or with a comma after it, as a list has it.)
    let only = only && own.iter().all(|c| is_key(*c) || is_between(*c));
    match only {
        true if is_line(first) => Line::Key,
        true if went => Line::Last,
        _ => Line::Other,
    }
}

// Returns: Where what follows a key's first line, which ends at ``from`` of ``text`` and has ``prefix`` before it, is no key's any
//   more, in a text that does not say where the key ends: it was cut off there, or only speaks of that first line, which is then
//   ``from``.
fn begun(text: &[u8], from: usize, prefix: &[u8]) -> usize {
    let (mut at, mut end, mut first) = (from, from, from);
    for (n, line) in text[from..].split_inclusive(|c| *c == b'\n').enumerate() {
        at += line.len();
        // (What is left of the first line has no prefix of its own.)
        let is = judged(line, if n == 0 { b"" } else { prefix }, end > from);
        match is {
            Line::Key | Line::Last => end = at - usize::from(line.ends_with(b"\n")),
            Line::Empty if end == from => first = at,
            Line::Empty => {}
            Line::Other => break,
        }
        if is == Line::Last && !text[at..].starts_with(b"=") {
            break;
        }
    }
    // (And what is a key's otherwise: written as one line.)
    let first = end.max(first);
    end = match onward(text, first) {
        none if none == first => end,
        more => more,
    };
    // What is left of the line that the text was cut off in.
    let last = end.max(first);
    let last = last + text[last..].iter().take_while(|c| is_between(**c)).count();
    let run = text[last..].iter().take_while(|c| is_key(**c)).count();
    let (run, rest) = text[last..].split_at(run);
    let is_cut = run.len() > 1 && !is_word(run) && !is_other(run);
    if is_cut && !rest.iter().any(u8::is_ascii_alphanumeric) {
        end = last + run.len();
    }
    end
}

// Returns: Where in ``text``, from ``at`` on, more lines are of a key that has no end, after others that came between: ``pieces``
//   says whether one line for itself counts, or only some together, each as wide as a key's. Nothing after the next armour.
fn later(text: &[u8], at: usize, prefix: &[u8], pieces: bool) -> Vec<Range<usize>> {
    let (mut at, to) = (at, text.len().min(at + MOST));
    let mut out: Vec<(Range<usize>, usize)> = Vec::new();
    for line in text[at..to].split_inclusive(|c| *c == b'\n') {
        let end = at + line.len();
        if memchr::memmem::find(line, b"-----BEGIN ").is_some()
            || memchr::memmem::find(line, b"-----END ").is_some()
        {
            break;
        }
        let is_one = judged(line, prefix, false) == Line::Key && {
            let line = plain(line);
            let own = without_prefix(&line, prefix).unwrap_or(&line).trim_ascii();
            pieces || WIDTHS.contains(&own.len()) && own.iter().all(|c| is_key(*c))
        };
        if is_one {
            let ends = end - usize::from(line.ends_with(b"\n"));
            match out
                .last_mut()
                .filter(|(last, _)| last.end + 1 >= at && !pieces)
            {
                Some((last, n)) => (last.end, *n) = (ends, *n + 1),
                None => out.push((at..ends, 1)),
            }
        }
        at = end;
    }
    let out = out.into_iter().filter(|(_, n)| pieces || *n > 1);
    out.map(|(place, _)| place).collect()
}

// Returns: Where the lines of a key that lead up to its last line, at ``to`` of ``text`` and with ``prefix`` before it, begin, not
//   before ``floor``; ``to`` where none do.
fn ended(text: &[u8], floor: usize, to: usize, prefix: &[u8]) -> usize {
    let start = back(text, floor, to, true);
    if prefix.trim_ascii().is_empty() {
        return start;
    }
    let (mut at, mut from) = (
        floor + memchr::memrchr(b'\n', &text[floor..to]).map_or(0, |i| i + 1),
        to,
    );
    while at > floor {
        let line = floor + memchr::memrchr(b'\n', &text[floor..at - 1]).map_or(0, |i| i + 1);
        match judged(&text[line..at], prefix, true) {
            Line::Key => from = line,
            Line::Last if from == to => from = line,
            Line::Empty => {}
            _ => break,
        }
        at = line;
    }
    start.min(from)
}

// Returns: The first line of ``text`` where it is the end of a key's own first line ("TE KEY-----"), and lines of a key follow it.
fn cut_sign(text: &[u8]) -> Option<Sign> {
    let most = &text[..text.len().min(80)];
    let line = &most[..memchr::memchr2(b'\n', b'\r', most)?];
    let cut = line.iter().take_while(|c| **c == b'-').count().min(4);
    let words = line[cut..].trim_ascii_end();
    let words = &words[..words.iter().rposition(|c| *c != b'-').map_or(0, |i| i + 1)];
    let dashes = line.trim_ascii_end().len()
        - if words.is_empty() {
            0
        } else {
            cut + words.len()
        };
    let is_cut = [&b"PRIVATE KEY"[..], b"PRIVATE KEY BLOCK"]
        .iter()
        .any(|all| all.ends_with(words) || words.ends_with(all));
    let is_cut = is_cut
        && (1..6).contains(&dashes)
        && words
            .iter()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || *c == b' ');
    (is_cut && begun(text, line.len(), b"") > line.len()).then_some(Sign {
        kind: Kind::Begins,
        at: 0..line.len(),
    })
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

// Returns: Where in ``text`` a private key is, or a part of one. One that begins and does not end goes on as long as its lines do.
fn places(text: &[u8]) -> Vec<Range<usize>> {
    let signs = signs(text);
    let mut out: Vec<Range<usize>> = Vec::new();
    let mut floor = 0;
    for (i, s) in signs.iter().enumerate() {
        if s.at.start < floor {
            continue;
        }
        let place = match s.kind {
            Kind::Begins => {
                // (One that begins before this one ends is another's.)
                let next = signs[i + 1..].iter().find(|s| s.kind != Kind::Gone);
                let ends = next.filter(|e| e.kind == Kind::Ends && e.at.start - s.at.end <= MOST);
                let to = next.map_or(text.len(), |next| next.at.start);
                match ends {
                    Some(end) => s.at.start..end.at.end,
                    None => {
                        let (text, before) = (&text[..to], prefix(text, s.at.start));
                        let end = begun(text, s.at.end, &before);
                        if end > s.at.end {
                            out.push(s.at.start..end);
                        }
                        out.extend(later(text, end, &before, false));
                        floor = out.last().map_or(floor, |place| place.end);
                        continue;
                    }
                }
            }
            // (Nothing of a key is before it: it is only spoken of.)
            Kind::Ends => match ended(text, floor, s.at.start, &prefix(text, s.at.start)) {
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
    marked(text, &places).map(|out| (out, places.len()))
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
    // The pieces with signs: where the first of them begins and the last ends, and which they are, with what is before them.
    let mut at = 0;
    let mut named = Vec::new();
    for (now, was) in pieces {
        let (signs, mine) = (signs(was), signs(now));
        if let (Some(first), Some(last), Some(from), Some(to)) =
            (signs.first(), signs.last(), mine.first(), mine.last())
        {
            let kinds = [first, last].map(|s| (s.kind, prefix(was, s.at.start)));
            named.push((at + from.at.start, at + to.at.end, kinds));
        }
        at += now.len() + 1;
    }
    // Where the parts are that go beyond the piece their sign is in, in order.
    let mut places: Vec<Range<usize>> = Vec::new();
    for (n, (from, to, [(first, before), (last, prefix)])) in named.iter().enumerate() {
        let (from, to) = (*from, *to);
        let floor = places.last().map_or(0, |p| p.end);
        if *first != Kind::Begins && from >= floor {
            let start = match first {
                Kind::Ends => ended(&text, floor, from, before),
                _ => back(&text, floor, from, false),
            };
            places.push(start..from);
        }
        if *last == Kind::Ends || to < floor {
            continue;
        }
        let next = named.get(n + 1).map_or(text.len(), |(from, ..)| *from);
        if *last == Kind::Gone {
            places.push(to..onward(&text, to));
            continue;
        }
        let at = begun(&text[..next], to, prefix);
        places.push(to..at);
        // (Another line may have come between two of a key's.)
        places.extend(later(&text[..next], at, prefix, true));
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

// Returns: Whether ``text``, the end of a longer one, begins with lines of a key, which its first line, before them, would say; also
//   where the text begins in the middle of a line.
pub fn may_be_amid(text: &[u8]) -> bool {
    let mut first = text.split(|c| *c == b'\n').take(3);
    onward(text, 0) > 0 || first.any(|line| judged(line, b"", false) == Line::Key)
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

// Returns: Whether all of ``line``, what stands before it left out, is of a key's letters.
fn is_alone(line: &[u8], prefix: &[u8]) -> bool {
    let line = plain(line);
    let own = without_prefix(&line, prefix).unwrap_or(&line).trim_ascii();
    own.iter().all(|c| is_key(*c) || is_between(*c))
}

// A key that began in one text and has not ended: what it goes on with in the next ones from the same place.
pub struct Open {
    // What stands before each of its lines.
    before: Vec<u8>,
    // How many more characters are looked at.
    left: usize,
    // Whether the last line was one of its own.
    went: bool,
    // Whether its first line was seen; else one was taken out, and it may have been all there was.
    sure: bool,
}

impl Open {
    // Goes on over the part of ``text`` from ``at`` to ``to``, ``within``: which begins in the middle of a line, and adds to
    //   ``hide`` where the key's lines are. Returns: Whether the key may still go on.
    fn goes_on(
        &mut self,
        text: &[u8],
        (mut at, to): (usize, usize),
        within: bool,
        hide: &mut Vec<Range<usize>>,
    ) -> bool {
        for (n, line) in text[at..to].split_inclusive(|c| *c == b'\n').enumerate() {
            let from = at;
            at += line.len();
            let armour = [&b"-----BEGIN "[..], b"-----END "];
            let is_other = armour
                .iter()
                .any(|a| memchr::memmem::find(line, a).is_some());
            if is_other || self.left < line.len() {
                return false;
            }
            self.left -= line.len();
            let is = judged(line, &self.before, self.went);
            let is_its = match is {
                Line::Empty => continue,
                // (After a line that is not the key's, only one that holds nothing else.)
                Line::Key => self.went || is_alone(line, &self.before),
                Line::Last => true,
                // (Its last one, or what it is checked by, where another came between.)
                Line::Other => {
                    let (line, mark) = (plain(line), b'=');
                    let own = without_prefix(&line, &self.before).unwrap_or(&line);
                    let own = own.trim_ascii();
                    let is_marked = own.first() == Some(&mark) || own.last() == Some(&mark);
                    is_marked && own.len() > 2 && own.iter().all(|c| is_key(*c))
                }
            };
            if is_its {
                let end = at - usize::from(line.ends_with(b"\n"));
                match hide.last_mut().filter(|last| last.end + 1 >= from) {
                    Some(last) => last.end = end,
                    None => hide.push(from..end),
                }
            } else if within && n == 0 {
                continue;
            } else if !self.sure {
                return false;
            }
            self.went = is == Line::Key;
        }
        true
    }
}

// Returns: ``text`` with MARK in each of ``places``; None where there are none.
fn marked(text: &[u8], places: &[Range<usize>]) -> Option<Vec<u8>> {
    let (mut out, mut at) = (Vec::with_capacity(text.len()), 0);
    for place in places {
        out.extend_from_slice(&text[at..place.start]);
        out.extend_from_slice(MARK.as_bytes());
        at = place.end;
    }
    out.extend_from_slice(&text[at..]);
    (!places.is_empty()).then_some(out)
}

// Takes ``text`` as the next one from a place where ``open`` is the key that has begun and not ended, and says there what is so
//   after it. Returns: ``text`` with MARK in the place of that key's lines, None where it has none; and where the key ends in
//   it, and all of it before that may be the key's, what stands before that last line: the texts before may hold more of it
//   (led_up).
pub fn next(open: &mut Option<Open>, text: &[u8]) -> (Option<Vec<u8>>, Option<Vec<u8>>) {
    if open.is_none() && !is_named(text) {
        return (None, None);
    }
    let signs = signs(text);
    let (mut hide, mut ends) = (Vec::new(), None);
    let head = signs.first().map_or(text.len(), |s| s.at.start);
    if let Some(key) = open
        && !key.goes_on(text, (0, head), false, &mut hide)
    {
        *open = None;
    }
    if let Some(first) = signs.first().filter(|s| s.kind == Kind::Ends) {
        let before = prefix(text, first.at.start);
        let start = ended(text, 0, first.at.start, &before);
        let rest = plain(&text[..start]);
        let rest = rest.trim_ascii();
        let is_all = rest.is_empty() || rest == before.trim_ascii();
        ends = is_all.then(|| before.into_owned());
    }
    if let Some(last) = signs.last() {
        *open = (last.kind != Kind::Ends).then(|| Open {
            before: prefix(text, last.at.start).into_owned(),
            left: MOST,
            went: true,
            sure: last.kind == Kind::Begins,
        });
        if let Some(key) = open
            && !key.goes_on(text, (last.at.end, text.len()), true, &mut hide)
        {
            *open = None;
        }
    }
    (marked(text, &hide), ends)
}

// Returns: How much of ``text``, which another from the same place follows, is of the key whose last line is in that one, with
//   ``prefix`` before it: where it begins, and whether more than a short last line is; None where nothing is. ``last``:
//   whether no other text came between.
pub fn led_up(text: &[u8], prefix: &[u8], last: bool) -> Option<(usize, bool)> {
    let (mut at, mut from) = (text.len(), None);
    while at > 0 {
        let line = memchr::memrchr(b'\n', &text[..at - 1]).map_or(0, |i| i + 1);
        match judged(&text[line..at], prefix, last && from.is_none()) {
            Line::Key => from = Some((line, true)),
            Line::Last => from = Some((line, false)),
            Line::Empty => {}
            Line::Other => break,
        }
        at = line;
    }
    from
}
