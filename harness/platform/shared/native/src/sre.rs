// harness/platform/shared/native/src/sre.rs
// Purpose: Regular expressions that find what Python's re finds: the patterns moved here from Haskap's Python
//   are kept as they were written, lookarounds, back references and Python's own ideas of a letter, a
//   space and of case with them, and positions are counted in characters. Matching never uses the
//   thread's own stack for its text, however long.
//   What is read of re's syntax: everything Haskap uses (no conditions, no possessive repeats, no
//   comments); anything else is an error when the pattern is made.
// Used by: record/redaction.rs and the parts in record/ and host/ that read text.

use std::collections::HashMap;

use crate::chars;

pub const IGNORECASE: u8 = 1;
pub const MULTILINE: u8 = 2;
pub const DOTALL: u8 = 4;

// As often as wanted.
const MANY: usize = usize::MAX;
// The most copies made of a repeated group.
const COPIES: usize = 400;

// What Python's re adds to a letter's own two cases (re._casefix), each group being one letter to it.
const SAME: &[&[u32]] = &[
    &[0x69, 0x131],
    &[0x73, 0x17f],
    &[0xb5, 0x3bc],
    &[0x345, 0x3b9, 0x1fbe],
    &[0x390, 0x1fd3],
    &[0x3b0, 0x1fe3],
    &[0x3b2, 0x3d0],
    &[0x3b5, 0x3f5],
    &[0x3b8, 0x3d1],
    &[0x3ba, 0x3f0],
    &[0x3c0, 0x3d6],
    &[0x3c1, 0x3f1],
    &[0x3c2, 0x3c3],
    &[0x3c6, 0x3d5],
    &[0x432, 0x1c80],
    &[0x434, 0x1c81],
    &[0x43e, 0x1c82],
    &[0x441, 0x1c83],
    &[0x442, 0x1c84, 0x1c85],
    &[0x44a, 0x1c86],
    &[0x463, 0x1c87],
    &[0x1c88, 0xa64b],
    &[0x1e61, 0x1e9b],
    &[0xfb05, 0xfb06],
];

fn same(c: u32) -> &'static [u32] {
    SAME.iter()
        .find(|g| g.contains(&c))
        .copied()
        .unwrap_or_default()
}

// ------------------------------------------------------------------ what a pattern says

// A kind of character (\w, \d, \s, and what is none of it).
#[derive(Clone, Copy, Debug, PartialEq)]
enum Kind {
    Word,
    Digit,
    Space,
}

fn is(kind: Kind, c: u32) -> bool {
    match kind {
        Kind::Word => chars::is_word(c),
        Kind::Digit => chars::is_digit(c),
        Kind::Space => chars::is_space(c),
    }
}

// A set of characters. ``ascii`` answers for the plain ones, whatever their case.
#[derive(Clone, Debug, Default)]
struct Set {
    neg: bool,
    any_case: bool,
    ranges: Vec<(u32, u32)>,
    kinds: Vec<(Kind, bool)>,
    ascii: u128,
}

impl Set {
    fn new(neg: bool, parts: &[(u32, u32)], kinds: Vec<(Kind, bool)>, any_case: bool) -> Self {
        let mut ranges = Vec::new();
        for (a, b) in parts {
            if !any_case {
                ranges.push((*a, *b));
                continue;
            }
            // (Past the first plane Python compares both cases with the range as it is written.)
            for c in *a..=(*b).min(0xffff) {
                let low = chars::lower(c);
                ranges.push((low, low));
                ranges.extend(same(low).iter().map(|c| (*c, *c)));
            }
            for c in (*a).max(0x10000)..=(*b).min(0x1ffff) {
                let low = chars::lower(c);
                ranges.push((low, low));
            }
            if *b >= 0x10000 {
                ranges.push(((*a).max(0x10000), *b));
            }
        }
        ranges.sort_unstable();
        let mut flat: Vec<(u32, u32)> = Vec::new();
        for (a, b) in ranges {
            match flat.last_mut() {
                Some(last) if a <= last.1.saturating_add(1) => last.1 = last.1.max(b),
                _ => flat.push((a, b)),
            }
        }
        let mut set = Set {
            neg,
            any_case,
            ranges: flat,
            kinds,
            ascii: 0,
        };
        for c in 0..128 {
            if set.slow(c) {
                set.ascii |= 1 << c;
            }
        }
        set
    }

    fn slow(&self, c: u32) -> bool {
        let c = if self.any_case { chars::lower(c) } else { c };
        let held =
            chars::within(&self.ranges, c) || self.kinds.iter().any(|(k, yes)| is(*k, c) == *yes);
        held != self.neg
    }

    fn has(&self, c: u32) -> bool {
        if c < 128 {
            self.ascii >> c & 1 == 1
        } else {
            self.slow(c)
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum At {
    // ^ and \A; ^ at any line
    Start,
    LineStart,
    // $, $ at any line, \Z
    End,
    LineEnd,
    VeryEnd,
    // \b, \B
    Edge,
    NoEdge,
}

#[derive(Clone, Debug)]
enum Node {
    Char(u32),
    Set(Set),
    Seq(Vec<Node>),
    Any(Vec<Node>),
    Repeat(Box<Node>, usize, usize, bool),
    Group(usize, Box<Node>),
    // ahead, it must not be there, what
    Look(bool, bool, Box<Node>),
    Back(usize, bool),
    At(At),
}

struct Parser<'a> {
    left: std::iter::Peekable<std::str::Chars<'a>>,
    flags: u8,
    groups: usize,
    names: HashMap<String, usize>,
}

type Read<T> = Result<T, String>;

impl Parser<'_> {
    fn take(&mut self, c: char) -> bool {
        self.left.next_if_eq(&c).is_some()
    }

    fn next(&mut self) -> Read<char> {
        self.left.next().ok_or_else(|| "it ends too soon".into())
    }

    // Returns: What stands up to ``end``, which is taken too.
    fn until(&mut self, end: char) -> Read<String> {
        let mut out = String::new();
        loop {
            match self.next()? {
                c if c == end => return Ok(out),
                c => out.push(c),
            }
        }
    }

    // Returns: One of several choices.
    fn choice(&mut self) -> Read<Node> {
        let mut all = vec![self.sequence()?];
        while self.take('|') {
            all.push(self.sequence()?);
        }
        Ok(if all.len() == 1 {
            all.swap_remove(0)
        } else {
            Node::Any(all)
        })
    }

    fn sequence(&mut self) -> Read<Node> {
        let mut all = Vec::new();
        while let Some(c) = self.left.peek() {
            if matches!(c, '|' | ')') {
                break;
            }
            let Some(one) = self.one()? else { continue };
            all.push(self.repeated(one)?);
        }
        Ok(Node::Seq(all))
    }

    // Returns: ``one`` as often as what follows it says.
    fn repeated(&mut self, one: Node) -> Read<Node> {
        let (min, max) = match self.left.peek() {
            Some('*') => (0, MANY),
            Some('+') => (1, MANY),
            Some('?') => (0, 1),
            Some('{') => {
                let mut ahead = self.left.clone();
                ahead.next();
                let mut said: String = ahead.collect();
                let Some(end) = said.find('}') else {
                    return Ok(one);
                };
                said.truncate(end);
                let number = |t: &str, none| {
                    if t.is_empty() {
                        Some(none)
                    } else {
                        t.parse().ok()
                    }
                };
                let (low, high) = said.split_once(',').unwrap_or((&said, &said));
                let (Some(low), Some(high)) = (number(low, 0), number(high, MANY)) else {
                    return Ok(one);
                };
                if said.is_empty() {
                    return Ok(one);
                }
                for _ in 0..=said.chars().count() {
                    self.left.next();
                }
                (low, high)
            }
            _ => return Ok(one),
        };
        // (The sign itself, or the end of the braces.)
        self.left.next();
        let lazy = self.take('?');
        if self.left.peek().is_some_and(|c| "*+?".contains(*c)) {
            return Err("a repeat of a repeat".into());
        }
        Ok(Node::Repeat(Box::new(one), min, max, lazy))
    }

    fn char(&self, c: u32) -> Node {
        let cased = chars::lower(c) != c || chars::upper(c) != c;
        if self.flags & IGNORECASE != 0 && cased {
            Node::Set(Set::new(false, &[(c, c)], Vec::new(), true))
        } else {
            Node::Char(c)
        }
    }

    // Returns: What one character, class or group of the pattern is; None for flags alone.
    fn one(&mut self) -> Read<Option<Node>> {
        let flags = self.flags;
        let has = |flag| flags & flag != 0;
        Ok(Some(match self.next()? {
            '.' if has(DOTALL) => Node::Set(Set::new(true, &[], Vec::new(), false)),
            '.' => Node::Set(Set::new(true, &[(10, 10)], Vec::new(), false)),
            '^' if has(MULTILINE) => Node::At(At::LineStart),
            '^' => Node::At(At::Start),
            '$' if has(MULTILINE) => Node::At(At::LineEnd),
            '$' => Node::At(At::End),
            '[' => self.set()?,
            '(' => return self.group(),
            '\\' => self.escaped()?,
            c @ ('*' | '+' | '?') => return Err(format!("nothing to repeat at {c}")),
            c => self.char(c.into()),
        }))
    }

    fn group(&mut self) -> Read<Option<Node>> {
        let was = self.flags;
        let mut number = 0;
        let mut look = None;
        if self.take('?') {
            match self.next()? {
                ':' => {}
                '=' => look = Some((true, false)),
                '!' => look = Some((true, true)),
                '<' if self.take('=') => look = Some((false, false)),
                '<' if self.take('!') => look = Some((false, true)),
                'P' if self.take('<') => {
                    let name = self.until('>')?;
                    self.groups += 1;
                    number = self.groups;
                    self.names.insert(name, number);
                }
                'P' if self.take('=') => {
                    let name = self.until(')')?;
                    let group = self.names.get(&name).ok_or("no such group")?;
                    return Ok(Some(Node::Back(*group, self.flags & IGNORECASE != 0)));
                }
                c => {
                    let mut c = c;
                    loop {
                        self.flags |= match c {
                            'i' => IGNORECASE,
                            'm' => MULTILINE,
                            's' => DOTALL,
                            'u' => 0,
                            c => return Err(format!("(?{c} is not read here")),
                        };
                        c = self.next()?;
                        if c == ')' {
                            return Ok(None);
                        }
                        if c == ':' {
                            break;
                        }
                    }
                }
            }
        } else {
            self.groups += 1;
            number = self.groups;
        }
        let inside = self.choice()?;
        if !self.take(')') {
            return Err("a group without its end".into());
        }
        self.flags = was;
        Ok(Some(match look {
            Some((ahead, not)) => {
                if !ahead && width(&inside).is_none() {
                    return Err("a look behind of no fixed width".into());
                }
                Node::Look(ahead, not, Box::new(inside))
            }
            None if number > 0 => Node::Group(number, Box::new(inside)),
            None => inside,
        }))
    }

    // Returns: The character code of ``n`` hexadecimal digits.
    fn code(&mut self, n: usize) -> Read<u32> {
        let digits: String = (0..n).map(|_| self.next()).collect::<Read<_>>()?;
        u32::from_str_radix(&digits, 16).map_err(|e| e.to_string())
    }

    // Returns: What stands after a backslash both in a class and outside one.
    fn letter(&mut self, c: char) -> Read<Result<(Kind, bool), u32>> {
        Ok(match c {
            'w' => Ok((Kind::Word, true)),
            'W' => Ok((Kind::Word, false)),
            'd' => Ok((Kind::Digit, true)),
            'D' => Ok((Kind::Digit, false)),
            's' => Ok((Kind::Space, true)),
            'S' => Ok((Kind::Space, false)),
            'n' => Err(10),
            'r' => Err(13),
            't' => Err(9),
            'f' => Err(12),
            'v' => Err(11),
            'a' => Err(7),
            'x' => Err(self.code(2)?),
            'u' => Err(self.code(4)?),
            'U' => Err(self.code(8)?),
            '0' => Err(0),
            c if c.is_ascii_alphanumeric() => return Err(format!("\\{c} is not read here")),
            c => Err(c.into()),
        })
    }

    fn escaped(&mut self) -> Read<Node> {
        let c = self.next()?;
        Ok(match c {
            'b' => Node::At(At::Edge),
            'B' => Node::At(At::NoEdge),
            'A' => Node::At(At::Start),
            'Z' => Node::At(At::VeryEnd),
            '1'..='9' => {
                let group = c as usize - '0' as usize;
                if group > self.groups || self.left.peek().is_some_and(char::is_ascii_digit) {
                    return Err(format!("\\{c} is not read here"));
                }
                Node::Back(group, self.flags & IGNORECASE != 0)
            }
            c => match self.letter(c)? {
                Ok(kind) => Node::Set(Set::new(false, &[], vec![kind], false)),
                Err(c) => self.char(c),
            },
        })
    }

    fn set(&mut self) -> Read<Node> {
        let neg = self.take('^');
        let (mut parts, mut kinds) = (Vec::new(), Vec::new());
        let mut begun = false;
        loop {
            let c = self.next()?;
            if c == ']' && begun {
                break;
            }
            begun = true;
            let low = match self.member(c)? {
                Ok(kind) => {
                    kinds.push(kind);
                    continue;
                }
                Err(low) => low,
            };
            let mut ahead = self.left.clone();
            if ahead.next() == Some('-') && ahead.next().is_some_and(|c| c != ']') {
                self.left.next();
                let c = self.next()?;
                let Err(high) = self.member(c)? else {
                    return Err("a range up to a kind".into());
                };
                if high < low {
                    return Err("a range that ends before it begins".into());
                }
                parts.push((low, high));
            } else {
                parts.push((low, low));
            }
        }
        let any_case = self.flags & IGNORECASE != 0;
        Ok(Node::Set(Set::new(neg, &parts, kinds, any_case)))
    }

    fn member(&mut self, c: char) -> Read<Result<(Kind, bool), u32>> {
        if c != '\\' {
            return Ok(Err(c.into()));
        }
        match self.next()? {
            'b' => Ok(Err(8)),
            c => self.letter(c),
        }
    }
}

// Returns: How many characters ``node`` always takes; None where that differs.
fn width(node: &Node) -> Option<usize> {
    match node {
        Node::Char(_) | Node::Set(_) => Some(1),
        Node::Seq(all) => all.iter().map(width).sum(),
        Node::Any(all) => {
            let first = width(all.first()?)?;
            all.iter().all(|n| width(n) == Some(first)).then_some(first)
        }
        Node::Repeat(n, min, max, _) if min == max => width(n)?.checked_mul(*min),
        Node::Group(_, n) => width(n),
        Node::Look(..) | Node::At(_) => Some(0),
        Node::Repeat(..) | Node::Back(..) => None,
    }
}

// Returns: Whether ``node`` can match nothing at all.
fn nullable(node: &Node) -> bool {
    match node {
        Node::Char(_) | Node::Set(_) => false,
        Node::Seq(all) => all.iter().all(nullable),
        Node::Any(all) => all.iter().any(nullable),
        Node::Repeat(n, min, ..) => *min == 0 || nullable(n),
        Node::Group(_, n) => nullable(n),
        Node::Look(..) | Node::At(_) | Node::Back(..) => true,
    }
}

// Adds the characters ``node`` can begin with to ``first`` (its last bit: any that is not plain).
// Returns: Whether what stands after it counts too.
fn begins(node: &Node, first: &mut (u128, bool)) -> bool {
    match node {
        Node::Char(c) => {
            if *c < 128 {
                first.0 |= 1 << c;
            } else {
                first.1 = true;
            }
            false
        }
        Node::Set(s) => {
            first.0 |= s.ascii;
            first.1 = true;
            false
        }
        Node::Seq(all) => all.iter().all(|n| begins(n, first)),
        Node::Any(all) => all.iter().fold(false, |on, n| begins(n, first) | on),
        Node::Repeat(n, min, max, _) => {
            if *max == 0 {
                return true;
            }
            begins(n, first) | (*min == 0)
        }
        Node::Group(_, n) => begins(n, first),
        Node::Look(..) | Node::At(_) => true,
        Node::Back(..) => {
            *first = (u128::MAX, true);
            true
        }
    }
}

// Returns: Texts in lower case (plain ones) of which every match of ``node`` holds one; None where there are
//   none.
fn needs(node: &Node) -> Option<Vec<Vec<u8>>> {
    match node {
        Node::Seq(all) => {
            let mut best: Option<Vec<Vec<u8>>> = None;
            let better = |new: Vec<Vec<u8>>, best: &mut Option<Vec<Vec<u8>>>| {
                let short = |all: &Vec<Vec<u8>>| all.iter().map(Vec::len).min().unwrap_or(0);
                if short(&new) > best.as_ref().map_or(0, short) {
                    *best = Some(new);
                }
            };
            let mut run = Vec::new();
            for n in all {
                if let Some(c) = plain(n) {
                    run.push(c);
                    continue;
                }
                better(vec![std::mem::take(&mut run)], &mut best);
                if let Some(new) = needs(n) {
                    better(new, &mut best);
                }
            }
            better(vec![run], &mut best);
            best
        }
        Node::Any(all) => {
            let each: Option<Vec<_>> = all.iter().map(needs).collect();
            Some(each?.concat())
        }
        Node::Repeat(n, min, ..) if *min > 0 => needs(n),
        Node::Group(_, n) => needs(n),
        n => plain(n).map(|c| vec![vec![c]]),
    }
}

// Returns: The plain letter (in lower case) that ``node`` is, in either case.
fn plain(node: &Node) -> Option<u8> {
    match node {
        Node::Char(c) => u8::try_from(*c)
            .ok()
            .filter(u8::is_ascii)
            .map(|c| c.to_ascii_lowercase()),
        Node::Set(s) if !s.neg && s.any_case && s.kinds.is_empty() => {
            let c = (0..128u8)
                .find(|c| s.ascii >> c & 1 == 1)?
                .to_ascii_lowercase();
            let both = 1u128 << c | 1u128 << c.to_ascii_uppercase();
            (s.ascii == both && s.ranges.iter().all(|(a, b)| a == b && folded(*a) == c))
                .then_some(c)
        }
        _ => None,
    }
}

// Returns: The plain letter that ``c`` is to a pattern of any case, 0xff for none.
fn folded(c: u32) -> u8 {
    match c {
        0..128 => (c as u8).to_ascii_lowercase(),
        0x130 | 0x131 => b'i',
        0x17f => b's',
        0x212a => b'k',
        _ => 0xff,
    }
}

// ------------------------------------------------------------------ the text it is matched on

// A text to search, its characters counted as Python counts them.
pub struct Subject<'a> {
    pub text: &'a [u8],
    // Its characters, and where each begins in ``text``; None for plain text, where both are the bytes.
    wide: Option<(Vec<u32>, Vec<u32>)>,
}

impl<'a> Subject<'a> {
    pub fn new(text: &'a [u8]) -> Self {
        let wide = (!text.is_ascii()).then(|| {
            let mut at = Vec::with_capacity(text.len());
            let all = chars::each(text)
                .map(|(i, c)| {
                    at.push(i as u32);
                    c
                })
                .collect();
            at.push(text.len() as u32);
            (all, at)
        });
        Subject { text, wide }
    }

    // Returns: How many characters it has.
    pub fn len(&self) -> usize {
        self.wide.as_ref().map_or(self.text.len(), |w| w.0.len())
    }

    // Returns: Where character ``i`` of it is in its bytes.
    pub fn byte(&self, i: usize) -> usize {
        match &self.wide {
            None => i.min(self.text.len()),
            Some((_, at)) => at.get(i).map_or(self.text.len(), |i| *i as usize),
        }
    }

    // Returns: Its characters from ``a`` up to ``b``.
    pub fn slice(&self, a: usize, b: usize) -> &'a [u8] {
        &self.text[self.byte(a)..self.byte(b).max(self.byte(a))]
    }

    // Returns: It in lower case, one byte a character, as Regex::needs are looked for in it.
    pub fn plain(&self) -> Vec<u8> {
        match &self.wide {
            None => self.text.to_ascii_lowercase(),
            Some((all, _)) => all.iter().map(|c| folded(*c)).collect(),
        }
    }
}

trait Units {
    fn len(&self) -> usize;
    fn at(&self, i: usize) -> u32;
}

impl Units for &[u8] {
    fn len(&self) -> usize {
        <[u8]>::len(self)
    }
    fn at(&self, i: usize) -> u32 {
        self[i].into()
    }
}

impl Units for &[u32] {
    fn len(&self) -> usize {
        <[u32]>::len(self)
    }
    fn at(&self, i: usize) -> u32 {
        self[i]
    }
}

// ------------------------------------------------------------------ matching

#[derive(Clone, Debug)]
enum Step {
    Char(u32),
    One(usize),
    // A character of a set, from ``min`` to ``max`` times, as few as will do when lazy.
    Run(usize, usize, usize, bool),
    // First one way, then the other.
    Fork(usize, usize),
    Go(usize),
    Save(usize),
    // Goes to the second where nothing was matched since the slot was saved.
    Empty(usize, usize),
    At(At),
    // ahead, it must not be there, its width, where what follows it is
    Look(bool, bool, usize, usize),
    Back(usize, bool),
    Done,
}

// What to go back to where the way taken fails.
enum Way {
    Go(usize, usize),
    Slot(usize, usize),
    // The step after the run; the least and the most it may still end at.
    Less(usize, usize, usize),
    // The run's step, where it is, how many more it may take.
    More(usize, usize, usize),
    Stop,
}

const NONE: usize = usize::MAX;

#[derive(Debug)]
pub struct Regex {
    steps: Vec<Step>,
    sets: Vec<Set>,
    slots: usize,
    groups: usize,
    names: HashMap<String, usize>,
    first: Option<(u128, bool)>,
    needs: Option<Vec<Vec<u8>>>,
}

// What was found: where each group is, in characters.
#[derive(Clone, Debug)]
pub struct Match {
    slots: Vec<usize>,
}

impl Match {
    pub fn start(&self) -> usize {
        self.slots[0]
    }

    pub fn end(&self) -> usize {
        self.slots[1]
    }

    // Returns: Where group ``i`` is, None where it took no part.
    pub fn group(&self, i: usize) -> Option<(usize, usize)> {
        let (a, b) = (*self.slots.get(2 * i)?, *self.slots.get(2 * i + 1)?);
        (a != NONE && b != NONE).then_some((a, b))
    }

    // Returns: The text of group ``i``, None where it took no part.
    pub fn text<'a>(&self, i: usize, of: &Subject<'a>) -> Option<&'a [u8]> {
        self.group(i).map(|(a, b)| of.slice(a, b))
    }
}

struct Builder {
    steps: Vec<Step>,
    sets: Vec<Set>,
    slots: usize,
}

impl Builder {
    fn set(&mut self, node: &Node) -> Option<usize> {
        let set = match node {
            Node::Char(c) => Set::new(false, &[(*c, *c)], Vec::new(), false),
            Node::Set(s) => s.clone(),
            Node::Seq(all) if all.len() == 1 => return self.set(&all[0]),
            _ => return None,
        };
        self.sets.push(set);
        Some(self.sets.len() - 1)
    }

    fn fork(&mut self, lazy: bool) -> usize {
        self.steps.push(if lazy {
            Step::Fork(NONE, self.steps.len() + 1)
        } else {
            Step::Fork(self.steps.len() + 1, NONE)
        });
        self.steps.len() - 1
    }

    // Has the open way of the fork at ``at`` go on from here.
    fn join(&mut self, at: usize) {
        let here = self.steps.len();
        if let Step::Fork(a, b) = &mut self.steps[at] {
            if *a == NONE {
                *a = here;
            } else {
                *b = here;
            }
        }
    }

    fn add(&mut self, node: &Node) -> Read<()> {
        match node {
            Node::Char(c) => self.steps.push(Step::Char(*c)),
            Node::Set(s) => {
                self.sets.push(s.clone());
                self.steps.push(Step::One(self.sets.len() - 1));
            }
            Node::Seq(all) => all.iter().try_for_each(|n| self.add(n))?,
            Node::Any(all) => {
                let mut ends = Vec::new();
                for (i, n) in all.iter().enumerate() {
                    if i + 1 == all.len() {
                        self.add(n)?;
                        break;
                    }
                    let fork = self.fork(false);
                    self.add(n)?;
                    ends.push(self.steps.len());
                    self.steps.push(Step::Go(NONE));
                    self.join(fork);
                }
                for at in ends {
                    self.steps[at] = Step::Go(self.steps.len());
                }
            }
            Node::Repeat(n, min, max, lazy) => {
                if let Some(set) = self.set(n) {
                    self.steps.push(Step::Run(set, *min, *max, *lazy));
                    return Ok(());
                }
                self.repeat(n, *min, *max, *lazy)?;
            }
            Node::Group(i, n) => {
                self.steps.push(Step::Save(2 * i));
                self.add(n)?;
                self.steps.push(Step::Save(2 * i + 1));
            }
            Node::Look(ahead, not, n) => {
                let at = self.steps.len();
                self.steps.push(Step::Done);
                self.add(n)?;
                self.steps.push(Step::Done);
                let wide = if *ahead { 0 } else { width(n).unwrap_or(0) };
                self.steps[at] = Step::Look(*ahead, *not, wide, self.steps.len());
            }
            Node::Back(i, any_case) => self.steps.push(Step::Back(*i, *any_case)),
            Node::At(at) => self.steps.push(Step::At(*at)),
        }
        Ok(())
    }

    fn repeat(&mut self, n: &Node, min: usize, max: usize, lazy: bool) -> Read<()> {
        let more = if max == MANY {
            0
        } else {
            max.saturating_sub(min)
        };
        if min + more > COPIES || self.steps.len() > 1 << 20 {
            return Err("a group repeated too often".into());
        }
        for _ in 0..min {
            self.add(n)?;
        }
        let slot = nullable(n).then(|| {
            self.slots += 1;
            self.slots - 1
        });
        let mut forks = Vec::new();
        let mut empty = Vec::new();
        for _ in 0..if max == MANY { 1 } else { more } {
            let fork = self.fork(lazy);
            forks.push(fork);
            if let Some(slot) = slot {
                self.steps.push(Step::Save(slot));
            }
            self.add(n)?;
            if let Some(slot) = slot {
                empty.push(self.steps.len());
                self.steps.push(Step::Empty(slot, NONE));
            }
            if max == MANY {
                self.steps.push(Step::Go(fork));
            }
        }
        forks.into_iter().for_each(|at| self.join(at));
        let here = self.steps.len();
        for at in empty {
            if let Step::Empty(_, to) = &mut self.steps[at] {
                *to = here;
            }
        }
        Ok(())
    }
}

impl Regex {
    // Returns: The regular expression ``pattern`` is to Python's re, with ``flags`` besides its own.
    // Errors: Why it is none, or none that is read here.
    pub fn new(pattern: &str, flags: u8) -> Read<Self> {
        let mut parser = Parser {
            left: pattern.chars().peekable(),
            flags,
            groups: 0,
            names: HashMap::new(),
        };
        let node = parser.choice()?;
        if parser.left.next().is_some() {
            return Err(format!("a ) too many in {pattern}"));
        }
        let mut made = Builder {
            steps: Vec::new(),
            sets: Vec::new(),
            slots: 2 * (parser.groups + 1),
        };
        made.add(&node)?;
        made.steps.push(Step::Done);
        let mut first = (0, false);
        let open = begins(&node, &mut first);
        Ok(Regex {
            steps: made.steps,
            sets: made.sets,
            slots: made.slots,
            groups: parser.groups,
            names: parser.names,
            first: (!open).then_some(first),
            needs: needs(&node),
        })
    }

    // Returns: Texts of which one is in every text this finds something in (Subject::plain), or None.
    pub fn needs(&self) -> Option<&[Vec<u8>]> {
        self.needs.as_deref()
    }

    // Returns: How many groups it has.
    pub fn groups(&self) -> usize {
        self.groups
    }

    // Returns: The number of group ``name``.
    pub fn named(&self, name: &str) -> Option<usize> {
        self.names.get(name).copied()
    }

    // Returns: What is found at or after character ``from`` of ``of`` (re.search with a start).
    pub fn find(&self, of: &Subject<'_>, from: usize) -> Option<Match> {
        self.next(of, from, false)
    }

    // ``moves``: what is found at ``from`` itself may not be empty.
    fn next(&self, of: &Subject<'_>, from: usize, moves: bool) -> Option<Match> {
        match &of.wide {
            None => self.scan(&of.text, from, moves),
            Some((all, _)) => self.scan(&all.as_slice(), from, moves),
        }
    }

    // Returns: What is found at the start of ``of`` (re.match).
    pub fn at_start(&self, of: &Subject<'_>) -> Option<Match> {
        self.here(of, 0, false)
    }

    // Returns: What is found right at character ``from`` (``whole``: up to the end of it all).
    fn here(&self, of: &Subject<'_>, from: usize, whole: bool) -> Option<Match> {
        let mut ways = Vec::new();
        match &of.wide {
            None => self.try_at(&of.text, from, whole, false, &mut ways),
            Some((all, _)) => self.try_at(&all.as_slice(), from, whole, false, &mut ways),
        }
    }

    // Returns: The match of all of ``of`` (re.fullmatch).
    pub fn whole(&self, of: &Subject<'_>) -> Option<Match> {
        self.here(of, 0, true)
    }

    // Returns: Whether ``text`` has something this finds (re.search).
    pub fn is_in(&self, text: &[u8]) -> bool {
        self.find(&Subject::new(text), 0).is_some()
    }

    // Returns: Whether all of ``text`` is what this finds (re.fullmatch).
    pub fn is_all(&self, text: &[u8]) -> bool {
        self.whole(&Subject::new(text)).is_some()
    }

    // Returns: Whether ``text`` begins with what this finds (re.match).
    pub fn begins(&self, text: &[u8]) -> bool {
        self.at_start(&Subject::new(text)).is_some()
    }

    // Yields: Each match in ``of``, none over another (re.finditer).
    pub fn all<'r, 's>(&'r self, of: &'r Subject<'s>) -> impl Iterator<Item = Match> + use<'r, 's> {
        let (mut from, mut moves) = (0, false);
        std::iter::from_fn(move || {
            let found = self.next(of, from, moves)?;
            (from, moves) = (found.end(), found.end() == found.start());
            Some(found)
        })
    }

    // Returns: ``text`` with each match replaced by what ``new`` gives (None: left as it is), and how many
    //   matches there were (re.subn).
    pub fn sub(
        &self,
        of: &Subject<'_>,
        mut new: impl FnMut(&Match) -> Option<Vec<u8>>,
    ) -> (Option<Vec<u8>>, usize) {
        let (mut out, mut done, mut n): (Option<Vec<u8>>, usize, usize) = (None, 0, 0);
        for m in self.all(of) {
            n += 1;
            if let Some(new) = new(&m) {
                let out = out.get_or_insert_with(|| Vec::with_capacity(of.text.len()));
                out.extend_from_slice(&of.text[done..of.byte(m.start())]);
                out.extend(new);
                done = of.byte(m.end());
            }
        }
        if let Some(out) = &mut out {
            out.extend_from_slice(&of.text[done..]);
        }
        (out, n)
    }

    // Returns: ``text`` with each match replaced by ``new``, as it is (re.sub).
    pub fn put(&self, text: &[u8], new: &str) -> Vec<u8> {
        let (out, _) = self.sub(&Subject::new(text), |_| Some(new.into()));
        out.unwrap_or_else(|| text.into())
    }

    // Returns: ``text`` cut at each match, at the first ``most`` when that is above 0 (re.split, for a pattern
    //   without groups).
    pub fn split<'s>(&self, text: &'s [u8], most: usize) -> Vec<&'s [u8]> {
        let of = Subject::new(text);
        let (mut out, mut done) = (Vec::new(), 0);
        for m in self.all(&of) {
            out.push(&text[done..of.byte(m.start())]);
            done = of.byte(m.end());
            if out.len() == most {
                break;
            }
        }
        out.push(&text[done..]);
        out
    }

    fn scan<U: Units>(&self, text: &U, from: usize, moves: bool) -> Option<Match> {
        let mut ways = Vec::new();
        let mut at = from;
        loop {
            if let Some((plain, other)) = self.first {
                while at < text.len() {
                    let c = text.at(at);
                    if if c < 128 { plain >> c & 1 == 1 } else { other } {
                        break;
                    }
                    at += 1;
                }
                if at >= text.len() {
                    return None;
                }
            }
            if let Some(found) = self.try_at(text, at, false, moves && at == from, &mut ways) {
                return Some(found);
            }
            at += 1;
            if at > text.len() || matches!(self.steps[0], Step::At(At::Start)) {
                return None;
            }
        }
    }

    fn try_at<U: Units>(
        &self,
        text: &U,
        at: usize,
        whole: bool,
        moves: bool,
        ways: &mut Vec<Way>,
    ) -> Option<Match> {
        let mut slots = vec![NONE; self.slots];
        ways.clear();
        let end = self.run(text, 0, at, &mut slots, ways, &|end| {
            !(whole && end != text.len() || moves && end == at)
        })?;
        slots.truncate(2 * (self.groups + 1));
        (slots[0], slots[1]) = (at, end);
        Some(Match { slots })
    }

    // Returns: Where the match of the steps from ``pc`` on, begun at ``at``, ends where ``fits`` takes it.
    fn run<U: Units>(
        &self,
        text: &U,
        mut pc: usize,
        mut at: usize,
        slots: &mut [usize],
        ways: &mut Vec<Way>,
        fits: &dyn Fn(usize) -> bool,
    ) -> Option<usize> {
        let base = ways.len();
        ways.push(Way::Stop);
        let len = text.len();
        loop {
            let on = match &self.steps[pc] {
                Step::Char(c) => {
                    let on = at < len && text.at(at) == *c;
                    at += 1;
                    pc += 1;
                    on
                }
                Step::One(s) => {
                    let on = at < len && self.sets[*s].has(text.at(at));
                    at += 1;
                    pc += 1;
                    on
                }
                Step::Run(s, min, max, lazy) => {
                    let set = &self.sets[*s];
                    let most = if *lazy { *min } else { *max };
                    let stop = at.saturating_add(most).min(len);
                    let mut to = at;
                    while to < stop && set.has(text.at(to)) {
                        to += 1;
                    }
                    let on = to - at >= *min;
                    if on && *lazy {
                        if max > min {
                            ways.push(Way::More(pc, to, max - min));
                        }
                    } else if on && to > at + min {
                        ways.push(Way::Less(pc + 1, at + min, to - 1));
                    }
                    at = to;
                    pc += 1;
                    on
                }
                Step::Fork(a, b) => {
                    ways.push(Way::Go(*b, at));
                    pc = *a;
                    true
                }
                Step::Go(to) => {
                    pc = *to;
                    true
                }
                Step::Save(slot) => {
                    ways.push(Way::Slot(*slot, slots[*slot]));
                    slots[*slot] = at;
                    pc += 1;
                    true
                }
                Step::Empty(slot, to) => {
                    pc = if slots[*slot] == at { *to } else { pc + 1 };
                    true
                }
                Step::At(what) => {
                    pc += 1;
                    let word = |i: usize| i < len && chars::is_word(text.at(i));
                    let edge = || len > 0 && (at > 0 && word(at - 1)) != word(at);
                    match what {
                        At::Start => at == 0,
                        At::LineStart => at == 0 || text.at(at - 1) == 10,
                        At::VeryEnd => at == len,
                        At::End => at == len || at + 1 == len && text.at(at) == 10,
                        At::LineEnd => at == len || text.at(at) == 10,
                        At::Edge => edge(),
                        At::NoEdge => len > 0 && !edge(),
                    }
                }
                Step::Look(ahead, not, wide, next) => {
                    let from = if *ahead {
                        Some(at)
                    } else {
                        at.checked_sub(*wide)
                    };
                    let kept = ways.len();
                    let was = slots.to_vec();
                    let found = from
                        .and_then(|from| self.run(text, pc + 1, from, slots, ways, &|_| true))
                        .is_some();
                    ways.truncate(kept);
                    if found && !*not {
                        // (What it found of the groups goes when the way it is on does.)
                        for (i, old) in was.iter().enumerate() {
                            if slots[i] != *old {
                                ways.push(Way::Slot(i, *old));
                            }
                        }
                    } else {
                        slots.copy_from_slice(&was);
                    }
                    pc = *next;
                    found != *not
                }
                Step::Back(group, any_case) => {
                    pc += 1;
                    match (slots[2 * group], slots[2 * group + 1]) {
                        (NONE, _) | (_, NONE) => false,
                        (a, b) => {
                            let fold = |c| if *any_case { chars::lower(c) } else { c };
                            let n = b.saturating_sub(a);
                            let on = at + n <= len
                                && (0..n).all(|i| fold(text.at(a + i)) == fold(text.at(at + i)));
                            at += n;
                            on
                        }
                    }
                }
                Step::Done => {
                    if fits(at) {
                        return Some(at);
                    }
                    false
                }
            };
            if on {
                continue;
            }
            // The way taken failed: the last one left open is next.
            loop {
                match ways.pop()? {
                    Way::Stop => {
                        ways.truncate(base);
                        return None;
                    }
                    Way::Slot(slot, old) => {
                        slots[slot] = old;
                        continue;
                    }
                    Way::Go(to, from) => (pc, at) = (to, from),
                    Way::Less(to, least, mut most) => {
                        // (Only where what follows can go on.)
                        let goes = |i: usize| match &self.steps[to] {
                            Step::Char(c) => i < len && text.at(i) == *c,
                            Step::One(s) => i < len && self.sets[*s].has(text.at(i)),
                            _ => true,
                        };
                        while most > least && !goes(most) {
                            most -= 1;
                        }
                        if !goes(most) {
                            continue;
                        }
                        if most > least {
                            ways.push(Way::Less(to, least, most - 1));
                        }
                        (pc, at) = (to, most);
                    }
                    Way::More(run, from, left) => {
                        let Step::Run(s, ..) = &self.steps[run] else {
                            continue;
                        };
                        if from >= len || !self.sets[*s].has(text.at(from)) {
                            continue;
                        }
                        if left > 1 {
                            let left = if left == MANY { MANY } else { left - 1 };
                            ways.push(Way::More(run, from + 1, left));
                        }
                        (pc, at) = (run + 1, from + 1);
                    }
                }
                break;
            }
        }
    }
}

// Returns: ``text`` as a pattern that finds just it (re.escape).
pub fn escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if "()[]{}?*+-|^$\\.&~# \t\n\r\x0b\x0c".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

// Declares a pattern kept as Python had it: ``pattern!(NAME, r"...")``, with flags after it. (Every one is made once by
//   the test below its own file's; one that is wrong never reaches a person.)
macro_rules! pattern {
    ($name:ident, $text:expr) => {
        pattern!($name, $text, 0);
    };
    ($name:ident, $text:expr, $flags:expr) => {
        static $name: std::sync::LazyLock<$crate::sre::Regex> = std::sync::LazyLock::new(|| {
            $crate::sre::Regex::new($text, $flags).expect("a pattern of Haskap's own")
        });
    };
}
pub(crate) use pattern;

#[cfg(test)]
mod tests {
    use super::*;

    fn found(pattern: &str, text: &str) -> Vec<String> {
        let re = Regex::new(pattern, 0).unwrap();
        let of = Subject::new(text.as_bytes());
        re.all(&of)
            .map(|m| String::from_utf8_lossy(m.text(0, &of).unwrap()).into())
            .collect()
    }

    #[test]
    fn it_finds_what_python_finds() {
        assert_eq!(found(r"a*", "baac"), ["", "aa", "", ""]);
        assert_eq!(
            found(r"(?i)ks", "KS \u{212a}\u{17f}"),
            ["KS", "\u{212a}\u{17f}"]
        );
        assert_eq!(found(r"(?<!\w)é+?(?=\w)", "éa xéa ééb"), ["é", "é"]);
        assert_eq!(
            found(r#"(['"])(.*?)\1"#, "'a\"b' \"c\""),
            ["'a\"b'", "\"c\""]
        );
        assert_eq!(found(r"a$", "a\na\n"), ["a"]);
        assert_eq!(found(r"(?m)^\w{2,3}$", "ab\nabcd\nabc"), ["ab", "abc"]);
        assert_eq!(found(r"(?:a|ab)(?:c|bcd)(?:d*)", "abcd"), ["abcd"]);
        assert_eq!(found(r"(?:x*)*y", "xxy"), ["xxy"]);
        assert_eq!(found(r"\b1\b", "\u{663}1 1\u{301} _1"), ["1"]);
    }

    #[test]
    fn a_long_text_does_not_fill_the_stack() {
        let long = "A_".repeat(300_000);
        assert_eq!(found(r"(?:[A-Z]_)*$", &long), [long.as_str(), ""]);
        assert!(
            !Regex::new(r"(?:[A-Z]_)*B", 0)
                .unwrap()
                .begins(long.as_bytes())
        );
    }

    #[test]
    fn what_a_match_must_hold_is_known() {
        let needs = |p: &str| Regex::new(p, 0).unwrap().needs().map(<[_]>::concat);
        assert_eq!(needs(r"(?i)x(?:ab|cd)+").as_deref(), Some(&b"abcd"[..]));
        assert_eq!(needs(r"\bsk-[a-z]{3}x").as_deref(), Some(&b"sk-"[..]));
        assert_eq!(needs(r"(?:ab)?\d"), None);
    }

    #[test]
    fn what_it_does_not_read_is_an_error() {
        for odd in [
            r"(",
            r"a)",
            r"[a",
            r"*a",
            r"(?<=a*)b",
            r"\q",
            r"(?x)a",
            r"a**",
        ] {
            assert!(Regex::new(odd, 0).is_err(), "{odd}");
        }
    }
}
