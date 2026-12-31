// harness/platform/shared/native/src/pyre.rs
// Purpose: Python's `re` for the parts that take a rule over with its pattern: a pattern written for Python
//   finds here what it finds there, \w, \d and \s being what they are to the Python that runs (chars.rs). A pattern runs on the text with each character it does not name put in the place of
//   its whole class (a word character, a digit, a space, any other), so that no pattern carries Unicode's
//   tables and none can tell apart what Python's would not.
//   Not as Python does it: after an empty match the search goes on one character further.
// Used by: checks, context, crews, documents, extract, github, memory and voice.

use std::borrow::Cow;
use std::ops::RangeInclusive;
use std::sync::{LazyLock, OnceLock};

use pyo3::prelude::*;
use regex_syntax::hir::{ClassUnicode, ClassUnicodeRange};

use crate::chars::{ALNUM, DECIMAL, LETTERS};

type Span = (u32, u32);

// How far a pattern with a look-around may go back over one text before it is taken to find nothing (may_be_in
// tells that apart).
const STEPS: usize = 200_000_000;

// The characters past ASCII that Python has as \w, as \d and as \s, as spans in order. (Python itself is never asked:
// these are made while a lock is held, and a thread that waits for that lock would keep Python from ever answering.)
static CLASSES: LazyLock<Classes> = LazyLock::new(|| Classes {
    word: past_ascii(&ALNUM),
    digit: past_ascii(&DECIMAL),
    space: ('\u{80}'..='\u{3000}')
        .filter(|c| c.is_whitespace())
        .map(|c| (c as u32, c as u32))
        .collect(),
});
static LETTERS_PAST_ASCII: LazyLock<Vec<Span>> = LazyLock::new(|| past_ascii(&LETTERS));

struct Classes {
    word: Vec<Span>,
    digit: Vec<Span>,
    space: Vec<Span>,
}

// Returns: The part of ``spans`` past ASCII.
fn past_ascii(spans: &[Span]) -> Vec<Span> {
    let past = spans.iter().filter(|s| s.1 >= 128);
    past.map(|s| (s.0.max(128), s.1)).collect()
}

fn within(spans: &[Span], c: char) -> bool {
    let c = c as u32;
    let at = spans.partition_point(|s| s.1 < c);
    spans.get(at).is_some_and(|s| s.0 <= c)
}

// Returns: Whether ``c`` is \w to Python (a letter or a digit of any script, or "_").
pub fn is_word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_' || (!c.is_ascii() && within(&CLASSES.word, c))
}

// Returns: Whether ``c`` is a letter to Python (str.isalpha).
pub fn is_alpha(c: char) -> bool {
    if c.is_ascii() {
        return c.is_ascii_alphabetic();
    }
    within(&LETTERS_PAST_ASCII, c)
}

// Returns: ``text`` as a pattern that finds just it (Python's re.escape; "/" and "_" stay as they are).
pub fn escaped(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if c.is_ascii() && !c.is_ascii_alphanumeric() && !"_/".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

// Returns: Whether ``c`` is \d to Python (str.isdecimal).
pub fn is_digit(c: char) -> bool {
    c.is_ascii_digit() || (!c.is_ascii() && within(&CLASSES.digit, c))
}

// Returns: Whether ``c`` is \s to Python (str.isspace).
pub fn is_space(c: char) -> bool {
    crate::py::is_space(c)
}

// Returns: The part of ``spans`` that ``class`` has.
fn shared(spans: &[Span], class: &[Span]) -> Vec<Span> {
    let mut out = vec![];
    for &(a, b) in spans {
        let from = class.partition_point(|s| s.1 < a);
        let of = class[from..].iter().take_while(|s| s.0 <= b);
        out.extend(of.map(|s| (s.0.max(a), s.1.min(b))));
    }
    out
}

fn merged(spans: impl IntoIterator<Item = Span>) -> Vec<Span> {
    let each = spans.into_iter().filter_map(|(a, b)| {
        Some(ClassUnicodeRange::new(
            char::from_u32(a)?,
            char::from_u32(b)?,
        ))
    });
    let class = ClassUnicode::new(each);
    let each = class.ranges().iter();
    each.map(|r| (r.start() as u32, r.end() as u32)).collect()
}

// Returns: ``spans`` with every character that is the same as one of them where case does not count.
fn folded(spans: Vec<Span>) -> Vec<Span> {
    let each = spans.into_iter().filter_map(|(a, b)| {
        Some(ClassUnicodeRange::new(
            char::from_u32(a)?,
            char::from_u32(b)?,
        ))
    });
    let mut class = ClassUnicode::new(each);
    class.case_fold_simple();
    let each = class.ranges().iter();
    each.map(|r| (r.start() as u32, r.end() as u32)).collect()
}

// Returns: ``spans`` as they stand inside a class.
fn listed(spans: &[Span]) -> String {
    spans
        .iter()
        .map(|(a, b)| {
            if a == b {
                format!("\\x{{{a:X}}}")
            } else {
                format!("\\x{{{a:X}}}-\\x{{{b:X}}}")
            }
        })
        .collect()
}

// What a pattern written for Python is read into.
enum Piece {
    Text(String),
    // \w, \d, \s, \b and their opposites, and whether it stands inside a class.
    Class(char, bool),
}

// A pattern as it is read: its pieces, the characters past ASCII it names, and what it needs.
struct Read {
    pieces: Vec<Piece>,
    named: Vec<Span>,
    ignores_case: bool,
    looks_around: bool,
}

const TURKISH: [char; 4] = ['i', 'I', 'ı', 'İ'];

struct Reader<'p> {
    pattern: &'p [char],
    at: usize,
    // The flags of each group that is open: i, m, s, x.
    flags: Vec<[bool; 4]>,
    out: Read,
}

impl Reader<'_> {
    fn peek(&self, ahead: usize) -> Option<char> {
        self.pattern.get(self.at + ahead).copied()
    }

    fn put(&mut self, text: &str) {
        if let Some(Piece::Text(last)) = self.out.pieces.last_mut() {
            last.push_str(text);
        } else {
            self.out.pieces.push(Piece::Text(text.into()));
        }
    }

    fn is(&self, flag: usize) -> bool {
        self.flags.last().is_some_and(|f| f[flag])
    }

    fn name(&mut self, from: char, to: char) {
        if !to.is_ascii() {
            self.out.named.push(((from as u32).max(0x80), to as u32));
        }
    }

    // Takes one character of the text the pattern names, outside a class.
    fn literal(&mut self, c: char) {
        if self.is(0) && TURKISH.contains(&c) {
            return self.put("[iIıİ]");
        }
        self.name(c, c);
        if r"\.+*?()|[]{}^$".contains(c) {
            self.put("\\");
        }
        self.put(c.encode_utf8(&mut [0; 4]));
    }

    // Returns: The character an escape stands for (after its "\"), None for a class or a place.
    fn escaped(&mut self) -> Option<char> {
        let c = self.peek(0)?;
        self.at += 1;
        let digits = match c {
            'x' => 2,
            'u' => 4,
            'U' => 8,
            _ => 0,
        };
        if digits > 0 {
            let hex: String = self.pattern[self.at..].iter().take(digits).collect();
            self.at += digits;
            return u32::from_str_radix(&hex, 16).ok().and_then(char::from_u32);
        }
        Some(match c {
            'n' => '\n',
            't' => '\t',
            'r' => '\r',
            'f' => '\x0c',
            'v' => '\x0b',
            'a' => '\x07',
            c if c.is_ascii_alphanumeric() => {
                self.at -= 1;
                return None;
            }
            c => c,
        })
    }

    // Takes a class, after its "[".
    fn class(&mut self) {
        self.put("[");
        if self.peek(0) == Some('^') {
            self.at += 1;
            self.put("^");
        }
        let start = self.at;
        while let Some(c) = self.peek(0) {
            self.at += 1;
            if c == ']' && self.at > start + 1 {
                break;
            }
            let from = if c == '\\' {
                match self.escaped() {
                    Some(c) => c,
                    None => {
                        let class = self.peek(0).unwrap_or('w');
                        self.at += 1;
                        if class == 'b' {
                            '\x08'
                        } else {
                            self.out.pieces.push(Piece::Class(class, true));
                            continue;
                        }
                    }
                }
            } else {
                c
            };
            let mut to = from;
            if self.peek(0) == Some('-') && self.peek(1).is_some_and(|c| c != ']') {
                self.at += 1;
                let end = self.peek(0).unwrap_or(from);
                self.at += 1;
                to = if end == '\\' {
                    self.escaped().unwrap_or(from)
                } else {
                    end
                };
            }
            self.name(from, to);
            self.put(&listed(&[(from as u32, to as u32)]));
            if self.is(0) && TURKISH.iter().any(|c| (from..=to).contains(c)) {
                self.put("iIıİ");
            }
        }
        self.put("]");
    }

    // Takes what follows a "(".
    fn group(&mut self) {
        let mut flags = self.flags.last().copied().unwrap_or_default();
        if self.peek(0) != Some('?') {
            self.flags.push(flags);
            return self.put("(");
        }
        let rest: String = self.pattern[self.at..].iter().take(4).collect();
        for start in ["?:", "?=", "?!", "?<=", "?<!", "?>", "?P<", "?P="] {
            if !rest.starts_with(start) {
                continue;
            }
            self.at += start.len();
            self.out.looks_around |= !matches!(start, "?:" | "?P<");
            self.put(&format!("({start}"));
            if start.starts_with("?P") {
                while let Some(c) = self.peek(0) {
                    self.at += 1;
                    self.put(c.encode_utf8(&mut [0; 4]));
                    if matches!(c, '>' | ')') {
                        break;
                    }
                }
            }
            if start != "?P=" {
                self.flags.push(flags);
            }
            return;
        }
        // (?i), (?i:...), (?-i:...), (?#...)
        self.at += 1;
        let mut on = true;
        while let Some(c) = self.peek(0) {
            self.at += 1;
            match c {
                '-' => on = false,
                'i' => flags[0] = on,
                'm' => flags[1] = on,
                's' => flags[2] = on,
                'x' => flags[3] = on,
                '#' => {
                    while self.peek(0).is_some_and(|c| c != ')') {
                        self.at += 1;
                    }
                }
                ')' => {
                    if let Some(open) = self.flags.last_mut() {
                        *open = flags;
                    }
                    self.out.ignores_case |= flags[0];
                    let i = if flags[0] { "(?i)" } else { "" };
                    return self.put(i);
                }
                ':' => {
                    self.out.ignores_case |= flags[0];
                    self.flags.push(flags);
                    return self.put(if flags[0] { "(?i:" } else { "(?-i:" });
                }
                _ => {}
            }
        }
    }

    // Takes a "{": the start of a count, or itself.
    fn brace(&mut self) {
        let inner: String = self.pattern[self.at..]
            .iter()
            .take_while(|c| **c != '}')
            .collect();
        let whole = self.pattern.get(self.at + inner.chars().count()) == Some(&'}');
        let (low, high) = inner.split_once(',').unwrap_or((&inner, "0"));
        let digits = |t: &str| t.chars().all(|c| c.is_ascii_digit());
        if !whole || inner.is_empty() || inner == "," || !digits(low) || !digits(high) {
            return self.literal('{');
        }
        self.at += inner.chars().count() + 1;
        let low = if low.is_empty() { "0" } else { low };
        let comma = if inner.contains(',') { "," } else { "" };
        let high = if inner.contains(',') { high } else { "" };
        self.put(&format!("{{{low}{comma}{high}}}"));
        self.lazy();
    }

    // Takes what may follow a repeat: "?" (the fewest), "+" (never given back).
    fn lazy(&mut self) {
        if let Some(c @ ('?' | '+')) = self.peek(0) {
            self.at += 1;
            self.out.looks_around |= c == '+';
            self.put(c.encode_utf8(&mut [0; 4]));
        }
    }

    fn read(mut self) -> Read {
        while let Some(c) = self.peek(0) {
            self.at += 1;
            match c {
                '\\' => match self.escaped() {
                    Some(c) => self.literal(c),
                    None => {
                        let class = self.peek(0).unwrap_or('w');
                        self.at += 1;
                        match class {
                            'A' => self.put(r"\A"),
                            'Z' => self.put(r"\z"),
                            '1'..='9' => {
                                self.out.looks_around = true;
                                self.put(&format!("\\{class}"));
                            }
                            _ => self.out.pieces.push(Piece::Class(class, false)),
                        }
                    }
                },
                '[' => self.class(),
                '(' => self.group(),
                ')' => {
                    self.flags.pop();
                    self.put(")");
                }
                '{' => self.brace(),
                '*' | '+' | '?' => {
                    self.put(c.encode_utf8(&mut [0; 4]));
                    self.lazy();
                }
                '|' => self.put("|"),
                '.' => self.put(if self.is(2) { r"[\s\S]" } else { r"[^\n]" }),
                '^' => self.put(if self.is(1) { "(?m:^)" } else { r"\A" }),
                '$' if self.is(1) => self.put("(?m:$)"),
                '$' => {
                    self.out.looks_around = true;
                    self.put(r"(?:\z|(?=\n\z))");
                }
                c if self.is(3) && is_space(c) => {}
                '#' if self.is(3) => {
                    while self.peek(0).is_some_and(|c| c != '\n') {
                        self.at += 1;
                    }
                }
                c => self.literal(c),
            }
        }
        self.out
    }
}

// The character that stands for all of a class a pattern does not name.
struct Stand {
    word: char,
    digit: char,
    space: char,
    other: char,
}

enum Engine {
    Plain(regex::Regex),
    Around(fancy_regex::Regex),
}

// A pattern of Python's.
pub struct Re {
    engine: Engine,
    // The same, only at the start of a text, and only for a whole one.
    pattern: String,
    around: bool,
    starts: OnceLock<Engine>,
    wholes: OnceLock<Engine>,
    named: Vec<Span>,
    stand: Stand,
}

pub type Lazy = LazyLock<Re>;

// What is made once and asks Python while it is (lower, casefold, normal). It is made before the lock that keeps it is
// taken, by two threads at once if it so happens: a thread that waited for that lock would keep Python from answering.
pub struct Once<T: 'static>(OnceLock<T>, fn() -> T);

impl<T> Once<T> {
    pub const fn new(make: fn() -> T) -> Self {
        Self(OnceLock::new(), make)
    }
}

impl<T> std::ops::Deref for Once<T> {
    type Target = T;

    fn deref(&self) -> &T {
        self.0.get().unwrap_or_else(|| {
            let made = (self.1)();
            self.0.get_or_init(|| made)
        })
    }
}

// Returns: The engine of ``pattern``. A pattern that is not sound is a fault in Haskap's own source: it
//   finds nothing here, and `cargo test` says so (see the parts' own tests).
fn engine(pattern: &str, around: bool) -> Result<Engine, String> {
    if around {
        let mut made = fancy_regex::RegexBuilder::new(pattern);
        made.backtrack_limit(STEPS);
        return made.build().map(Engine::Around).map_err(|e| e.to_string());
    }
    regex::Regex::new(pattern)
        .map(Engine::Plain)
        .map_err(|e| e.to_string())
}

impl Re {
    // Returns: ``pattern`` as Python's re.compile reads it, with ``flags`` of "imsx".
    // Errors: What is wrong with it.
    pub fn read(pattern: &str, flags: &str) -> Result<Re, String> {
        let chars: Vec<char> = pattern.chars().collect();
        let open = ['i', 'm', 's', 'x'].map(|f| flags.contains(f));
        let read = Reader {
            pattern: &chars,
            at: 0,
            flags: vec![open],
            out: Read {
                pieces: vec![],
                named: vec![],
                ignores_case: open[0],
                looks_around: false,
            },
        }
        .read();
        let mut named = read.named;
        if read.ignores_case {
            // (The letters past ASCII that are some ASCII letter's other case.)
            named.extend([(0x130, 0x131), (0x17f, 0x17f), (0x212a, 0x212a)]);
            named = folded(named);
            named.retain(|s| s.1 >= 0x80);
        }
        let named = merged(named.into_iter().map(|(a, b)| (a.max(0x80), b)));
        let free = |of: &[char]| {
            let one = of.iter().find(|c| !within(&named, **c));
            one.copied().unwrap_or(of[0])
        };
        let stand = Stand {
            word: free(&['ª', 'ĸ', 'ƻ', 'ƀ', 'क']),
            digit: free(&['\u{660}', '\u{966}', '\u{e50}', '\u{1040}']),
            space: free(&['\u{2003}', '\u{1680}', '\u{3000}']),
            other: free(&['\u{80}', '\u{81}', '\u{a6}', '\u{ac}']),
        };
        let mut classes_named = [vec![], vec![], vec![]];
        // (Whether \b, asked of the characters named, would answer otherwise than Python.)
        let mut plain_edge = true;
        if !named.is_empty() {
            let of = &*CLASSES;
            classes_named = [&of.word, &of.digit, &of.space].map(|c| shared(&named, c));
            let has = |c: char| within(&classes_named[0], c);
            let each = named.iter().flat_map(|s| s.0..=s.1);
            let mut each = each.filter_map(char::from_u32);
            plain_edge = each.all(|c| regex_syntax::is_word_character(c) == has(c));
        }
        let inside = |class: char| {
            let (ascii, stand, named) = match class.to_ascii_lowercase() {
                'd' => (
                    r"0-9".to_string(),
                    String::from(stand.digit),
                    &classes_named[1],
                ),
                's' => (
                    r"\t-\r\x1c-\x20".to_string(),
                    String::from(stand.space),
                    &classes_named[2],
                ),
                _ => (
                    r"0-9A-Za-z_".to_string(),
                    format!("{}{}", stand.word, stand.digit),
                    &classes_named[0],
                ),
            };
            format!("{ascii}{stand}{}", listed(named))
        };
        let (word, mut around) = (inside('w'), read.looks_around);
        let mut out = String::new();
        if open[0] {
            out.push_str("(?i)");
        }
        for piece in read.pieces {
            match piece {
                Piece::Text(text) => out.push_str(&text),
                // (What a class has is said without case: (?i) would add letters to it.)
                Piece::Class(c @ ('w' | 'd' | 's'), true) => out.push_str(&inside(c)),
                Piece::Class(c @ ('W' | 'D' | 'S'), true) => {
                    out.push_str(&format!("[^{}]", inside(c)));
                }
                Piece::Class(c @ ('w' | 'd' | 's'), false) => {
                    out.push_str(&format!("(?-i:[{}])", inside(c)));
                }
                Piece::Class(c @ ('W' | 'D' | 'S'), false) => {
                    out.push_str(&format!("(?-i:[^{}])", inside(c)));
                }
                Piece::Class(c @ ('b' | 'B'), _) if plain_edge => {
                    out.push('\\');
                    out.push(c);
                }
                Piece::Class('b', _) => {
                    around = true;
                    out.push_str(&format!(
                        "(?-i:(?<=[{word}])(?![{word}])|(?<![{word}])(?=[{word}]))"
                    ));
                }
                Piece::Class('B', _) => {
                    around = true;
                    out.push_str(&format!(
                        "(?-i:(?<=[{word}])(?=[{word}])|(?<![{word}])(?![{word}]))"
                    ));
                }
                Piece::Class(c, _) => return Err(format!("\\{c} is not read here")),
            }
        }
        Ok(Re {
            engine: engine(&out, around)?,
            pattern: out,
            around,
            starts: OnceLock::new(),
            wholes: OnceLock::new(),
            named,
            stand,
        })
    }

    // Returns: ``pattern``, one of Haskap's own (see engine).
    pub fn new(pattern: &str, flags: &str) -> Re {
        Re::read(pattern, flags).unwrap_or_else(|why| {
            debug_assert!(false, "{pattern}: {why}");
            Re::nothing()
        })
    }

    // Returns: The pattern that matches nothing.
    fn nothing() -> Re {
        Re {
            engine: Engine::Plain(regex::Regex::new(r"[^\s\S]").expect("a sound pattern")),
            pattern: r"[^\s\S]".into(),
            around: false,
            starts: OnceLock::new(),
            wholes: OnceLock::new(),
            named: vec![],
            stand: Stand {
                word: 'ª',
                digit: '\u{660}',
                space: '\u{2003}',
                other: '\u{80}',
            },
        }
    }

    // Returns: ``text`` as the pattern reads it (see the header), and where each place in it is in ``text``.
    fn seen<'t>(&self, text: &'t str) -> (Cow<'t, str>, Vec<(usize, usize)>) {
        if text.is_ascii() {
            return (text.into(), vec![]);
        }
        let of = &*CLASSES;
        let (mut out, mut places) = (String::with_capacity(text.len()), vec![]);
        for (at, c) in text.char_indices() {
            let put = if c.is_ascii() || within(&self.named, c) {
                c
            } else if within(&of.digit, c) {
                self.stand.digit
            } else if within(&of.word, c) {
                self.stand.word
            } else if within(&of.space, c) {
                self.stand.space
            } else {
                self.stand.other
            };
            out.push(put);
            if put.len_utf8() != c.len_utf8() {
                places.push((out.len(), at + c.len_utf8()));
            }
        }
        (out.into(), places)
    }

    fn at_start(&self) -> &Engine {
        self.starts.get_or_init(|| {
            engine(&format!(r"\A(?:{})", self.pattern), self.around).unwrap_or(Re::nothing().engine)
        })
    }

    fn of_all(&self) -> &Engine {
        self.wholes.get_or_init(|| {
            engine(&format!(r"\A(?:{})\z", self.pattern), self.around)
                .unwrap_or(Re::nothing().engine)
        })
    }

    // Returns: Python's pattern.search(text).
    pub fn search<'t>(&self, text: &'t str) -> Option<Found<'t>> {
        let (seen, places) = self.seen(text);
        found(&self.engine, text, &seen, &places, 0)
    }

    // Returns: Python's pattern.match(text).
    pub fn starts<'t>(&self, text: &'t str) -> Option<Found<'t>> {
        let (seen, places) = self.seen(text);
        found(self.at_start(), text, &seen, &places, 0)
    }

    // Returns: Python's pattern.fullmatch(text).
    pub fn whole<'t>(&self, text: &'t str) -> Option<Found<'t>> {
        let (seen, places) = self.seen(text);
        found(self.of_all(), text, &seen, &places, 0)
    }

    // Returns: Whether the pattern is anywhere in ``text``.
    pub fn is_in(&self, text: &str) -> bool {
        self.may_be_in(text).unwrap_or(false)
    }

    // Returns: Whether the pattern is anywhere in ``text``, None when that took too much to tell: what a safety
    //   check must not take for "no".
    pub fn may_be_in(&self, text: &str) -> Option<bool> {
        let (seen, _) = self.seen(text);
        match &self.engine {
            Engine::Plain(re) => Some(re.is_match(&seen)),
            Engine::Around(re) => re.is_match(&seen).ok(),
        }
    }

    // Returns: Python's list(pattern.finditer(text)).
    pub fn all<'t>(&self, text: &'t str) -> Vec<Found<'t>> {
        let (seen, places) = self.seen(text);
        let (mut out, mut from) = (vec![], 0);
        while from <= seen.len() {
            let Some(one) = spans(&self.engine, &seen, from) else {
                break;
            };
            let Some((start, end)) = one[0] else { break };
            from = if start == end {
                end + seen[end..].chars().next().map_or(1, char::len_utf8)
            } else {
                end
            };
            out.push(Found::of(text, one, &places));
        }
        out
    }

    // Returns: Python's pattern.findall(text), for a pattern with no group.
    pub fn texts<'t>(&self, text: &'t str) -> Vec<&'t str> {
        self.all(text).iter().map(|m| m.text(0)).collect()
    }

    // Returns: Python's pattern.sub(put, text).
    pub fn put(&self, text: &str, put: impl FnMut(&Found<'_>) -> String) -> String {
        self.put_first(text, 0, put).0
    }

    // Returns: Python's pattern.subn(put, text, most): the text and how many were put (``most`` 0: all).
    pub fn put_first(
        &self,
        text: &str,
        most: usize,
        mut put: impl FnMut(&Found<'_>) -> String,
    ) -> (String, usize) {
        let mut all = self.all(text);
        if most > 0 {
            all.truncate(most);
        }
        if all.is_empty() {
            return (text.into(), 0);
        }
        let (mut out, mut last) = (String::with_capacity(text.len()), 0);
        for m in &all {
            let (start, end) = m.span();
            out.push_str(&text[last..start]);
            out.push_str(&put(m));
            last = end;
        }
        out.push_str(&text[last..]);
        (out, all.len())
    }

    // Returns: Python's pattern.sub(with, text), ``with`` a text that names no group.
    pub fn swap(&self, text: &str, with: &str) -> String {
        self.put(text, |_| with.into())
    }

    // Returns: Python's pattern.split(text), for a pattern with no group.
    pub fn split<'t>(&self, text: &'t str) -> Vec<&'t str> {
        let (mut out, mut last) = (vec![], 0);
        for m in self.all(text) {
            let (start, end) = m.span();
            out.push(&text[last..start]);
            last = end;
        }
        out.push(&text[last..]);
        out
    }
}

type Spans = Vec<Option<(usize, usize)>>;

fn spans(engine: &Engine, seen: &str, from: usize) -> Option<Spans> {
    match engine {
        Engine::Plain(re) => {
            let found = re.captures_at(seen, from)?;
            let each = found.iter().map(|g| g.map(|g| (g.start(), g.end())));
            Some(each.collect())
        }
        Engine::Around(re) => {
            let found = re.captures_from_pos(seen, from).ok()??;
            let each = found.iter().map(|g| g.map(|g| (g.start(), g.end())));
            Some(each.collect())
        }
    }
}

fn found<'t>(
    engine: &Engine,
    text: &'t str,
    seen: &str,
    places: &[(usize, usize)],
    from: usize,
) -> Option<Found<'t>> {
    Some(Found::of(text, spans(engine, seen, from)?, places))
}

// A match (Python's re.Match).
pub struct Found<'t> {
    of: &'t str,
    spans: Spans,
}

impl<'t> Found<'t> {
    fn of(of: &'t str, mut spans: Spans, places: &[(usize, usize)]) -> Self {
        if !places.is_empty() {
            let real = |at: usize| {
                let past = places.partition_point(|p| p.0 <= at);
                let last = past.checked_sub(1).map(|i| places[i]);
                last.map_or(at, |(there, here)| here + (at - there))
            };
            for span in spans.iter_mut().flatten() {
                *span = (real(span.0), real(span.1));
            }
        }
        Found { of, spans }
    }

    // Returns: Where the match is.
    pub fn span(&self) -> (usize, usize) {
        self.spans[0].unwrap_or_default()
    }

    // Returns: Where group ``n`` is, None for one that took no part.
    pub fn group(&self, n: usize) -> Option<(usize, usize)> {
        self.spans.get(n).copied().flatten()
    }

    // Returns: The text of group ``n``, None for one that took no part.
    pub fn get(&self, n: usize) -> Option<&'t str> {
        self.group(n).map(|(a, b)| &self.of[a..b])
    }

    // Returns: The text of group ``n``, "" for one that took no part.
    pub fn text(&self, n: usize) -> &'t str {
        self.get(n).unwrap_or_default()
    }
}

// Texts from Python as Rust can hold them: half of a pair (half an emoji), which Rust's text cannot have, is
// kept as a character no one uses, and given back as the half it was.
#[derive(Clone, Copy)]
pub struct Halves(Option<u32>);

const HALVES: RangeInclusive<u32> = 0xD800..=0xDFFF;

impl Halves {
    // Returns: What stands for the halves in ``texts``, and ``texts``.
    pub fn of<const N: usize>(texts: [&Bound<'_, PyAny>; N]) -> PyResult<(Halves, [String; N])> {
        let mut out = std::array::from_fn(|_| String::new());
        let halves = Self::read(&texts, &mut out)?;
        Ok((halves, out))
    }

    // Returns: What stands for the halves in ``texts``, and ``texts``.
    pub fn many(texts: &[Bound<'_, PyAny>]) -> PyResult<(Halves, Vec<String>)> {
        let mut out = vec![String::new(); texts.len()];
        let halves = Self::read(&texts.iter().collect::<Vec<_>>(), &mut out)?;
        Ok((halves, out))
    }

    // Returns: ``text`` with its halves as this, and what stands for them in both.
    pub fn take(self, text: &Bound<'_, PyAny>) -> PyResult<(Halves, String)> {
        let (halves, [read]) = Halves::of([text])?;
        let Halves(Some(at)) = self else {
            return Ok((halves, read));
        };
        let Halves(Some(there)) = halves else {
            return Ok((self, read));
        };
        let moved = read.chars().map(|c| match c as u32 {
            c if (there..there + 0x800).contains(&c) => at + (c - there),
            c => c,
        });
        Ok((self, moved.filter_map(char::from_u32).collect()))
    }

    fn read(texts: &[&Bound<'_, PyAny>], into: &mut [String]) -> PyResult<Halves> {
        let mut sound = true;
        for (text, out) in texts.iter().zip(&mut *into) {
            match text.cast::<pyo3::types::PyString>()?.to_str() {
                Ok(text) => *out = text.into(),
                Err(_) => sound = false,
            }
        }
        if sound {
            return Ok(Halves(None));
        }
        let mut units: Vec<Vec<u32>> = vec![];
        for text in texts {
            let raw = text.call_method1("encode", ("utf-32-le", "surrogatepass"))?;
            let raw: Vec<u8> = raw.extract()?;
            let each = raw.as_chunks::<4>().0.iter();
            units.push(each.map(|b| u32::from_le_bytes(*b)).collect());
        }
        // (The first stretch of plane 9 or up, where no character is, that no text here has one of.)
        let used = |at: u32| units.iter().flatten().any(|c| (at..at + 0x800).contains(c));
        let at = (0x9_0000..0xE_0000).step_by(0x800).find(|at| !used(*at));
        let at = at.unwrap_or(0x9_0000);
        for (units, out) in units.iter().zip(into) {
            let each = units.iter().map(|c| match c {
                c if HALVES.contains(c) => at + (c - HALVES.start()),
                c => *c,
            });
            *out = each.filter_map(char::from_u32).collect();
        }
        Ok(Halves(Some(at)))
    }

    // Returns: ``text`` as Python's, each half given back.
    pub fn back<'py>(self, py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyAny>> {
        use pyo3::types::PyString;
        let Some(at) = self.0 else {
            return Ok(PyString::new(py, text).into_any());
        };
        let raw: Vec<u8> = text
            .chars()
            .map(|c| match c as u32 {
                c if (at..at + 0x800).contains(&c) => HALVES.start() + (c - at),
                c => c,
            })
            .flat_map(u32::to_le_bytes)
            .collect();
        pyo3::types::PyBytes::new(py, &raw).call_method1("decode", ("utf-32-le", "surrogatepass"))
    }
}

// Returns: What Python's ``method`` of str makes of ``text``.
fn asked(text: &str, method: &str) -> String {
    let made = Python::attach(|py| -> PyResult<String> {
        pyo3::types::PyString::new(py, text)
            .call_method0(method)?
            .extract()
    });
    made.unwrap_or_else(|_| text.into())
}

// Returns: Python's text.lower().
pub fn lower(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    asked(text, "lower")
}

// Returns: Python's text.casefold().
pub fn casefold(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    asked(text, "casefold")
}

// Returns: Python's unicodedata.normalize(form, text).
pub fn normal<'t>(form: &str, text: &'t str) -> Cow<'t, str> {
    if text.is_ascii() {
        return text.into();
    }
    let made = Python::attach(|py| -> PyResult<String> {
        py.import("unicodedata")?
            .call_method1("normalize", (form, text))?
            .extract()
    });
    made.map_or(text.into(), Cow::from)
}

// Returns: Python's text.strip().
pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

// Returns: Python's " ".join(text.split()).
pub fn one_line(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for word in crate::py::words(text) {
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(word);
    }
    out
}

// Returns: How many characters ``text`` has (Python's len).
pub fn len(text: &str) -> usize {
    if text.is_ascii() {
        text.len()
    } else {
        text.chars().count()
    }
}

// Returns: Python's text.splitlines().
pub fn lines(text: &str) -> Vec<&str> {
    let ended = lines_and_ends(text).into_iter();
    ended.map(|(line, _)| line).collect()
}

// Returns: Each line of ``text`` (Python's splitlines) without its end, and with it.
pub fn lines_and_ends(text: &str) -> Vec<(&str, &str)> {
    let (mut out, mut from, mut each) = (vec![], 0, text.char_indices().peekable());
    while let Some((at, c)) = each.next() {
        let ends = matches!(
            c,
            '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
        );
        if !ends {
            continue;
        }
        let mut next = at + c.len_utf8();
        if c == '\r' && each.peek().is_some_and(|n| n.1 == '\n') {
            each.next();
            next += 1;
        }
        out.push((&text[from..at], &text[from..next]));
        from = next;
    }
    if from < text.len() {
        out.push((&text[from..], &text[from..]));
    }
    out
}

// What the comparison of this file with Python's re calls.
#[pymodule(name = "pyre")]
pub mod part {
    use super::*;

    type Found = Option<Spans>;

    // Returns: The groups' places of (search, match, fullmatch), and of finditer's matches.
    #[pyfunction]
    fn tried(
        pattern: &str,
        flags: &str,
        text: &str,
    ) -> PyResult<(Found, Found, Found, Vec<Spans>)> {
        let re = Re::read(pattern, flags).map_err(pyo3::exceptions::PyValueError::new_err)?;
        let of = |f: Option<super::Found<'_>>| f.map(|f| f.spans);
        Ok((
            of(re.search(text)),
            of(re.starts(text)),
            of(re.whole(text)),
            re.all(text).into_iter().map(|f| f.spans).collect(),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Every character this Python knows (one that is newer than its Unicode is not looked at).
    #[test]
    fn a_letter_a_digit_and_a_space_are_what_python_says() {
        let asked = c"[(c, bool(re.match(r'\\w', chr(c))), bool(re.match(r'\\d', chr(c))), \
                      bool(re.match(r'\\s', chr(c))), chr(c).isalpha()) \
                      for re, u in [(__import__('re'), __import__('unicodedata'))] for c in range(0x110000) \
                      if u.category(chr(c)) not in ('Cn', 'Cs')]";
        type Row = (u32, bool, bool, bool, bool);
        Python::initialize();
        let all: Vec<Row> =
            Python::attach(|py| py.eval(asked, None, None)?.extract::<Vec<Row>>()).unwrap();
        assert!(all.len() > 140_000);
        let space = |c: char| c.is_ascii_whitespace() || matches!(c, '\x0b' | '\x1c'..='\x1f');
        for (n, word, digit, blank, alpha) in all {
            let c = char::from_u32(n).unwrap();
            let is_blank = if c.is_ascii() {
                space(c)
            } else {
                within(&CLASSES.space, c)
            };
            assert_eq!(
                (is_word(c), is_digit(c), is_blank, is_alpha(c)),
                (word, digit, blank, alpha),
                "{n:x}"
            );
        }
    }
}
