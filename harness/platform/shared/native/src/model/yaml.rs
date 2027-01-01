// harness/platform/shared/native/src/model/yaml.rs
// Purpose: Reads the YAML Haskap's manifests are written in: mappings, lists, plain, quoted and folded texts,
//   [flow, collections], comments and anchors, each as PyYAML's safe loader reads it. What is rarer than that
//   (tags, merges, dates, tabs, a mistake) is not read here at all: the caller asks PyYAML for that file, so
//   it is read, or refused, in its words.
// Used by: entries/manifest_part.rs, entries/packs.rs, custom_entries/manifest.rs.

use std::collections::HashMap;

use super::value::{DEEPEST, Texts, Value};

// The longest key on one line (YAML's own bound is 1,024).
const KEY: usize = 1000;

struct Reader<'a> {
    text: &'a str,
    at: usize,
    texts: &'a mut Texts,
    // What each &anchor names.
    named: HashMap<&'a str, Value>,
    // Whether one of them stands anywhere again (*name).
    aliased: bool,
    deep: usize,
}

// Returns: The document ``text``, or None when PyYAML has to read it.
pub fn read(text: &str, texts: &mut Texts) -> Option<Value> {
    read_told(text, texts).map(|(made, _)| made)
}

// Returns: The same, and whether an alias (*name) stands in it.
pub fn read_told(text: &str, texts: &mut Texts) -> Option<(Value, bool)> {
    let odd = |c: char| {
        (c < ' ' && c != '\n')
            || ('\x7f'..='\u{9f}').contains(&c)
            || matches!(
                c,
                '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}'
            )
    };
    let mark =
        |line: &str| line.starts_with("---") || line.starts_with("...") || line.starts_with('%');
    if text.contains(odd) || text.split('\n').any(mark) {
        return None;
    }
    let mut r = Reader {
        text,
        at: 0,
        texts,
        named: HashMap::new(),
        aliased: false,
        deep: 0,
    };
    r.skip();
    r.peek()?;
    let made = r.block(-1)?;
    r.peek().is_none().then_some((made, r.aliased))
}

fn blank(c: Option<u8>) -> bool {
    matches!(c, None | Some(b' ' | b'\n'))
}

impl<'a> Reader<'a> {
    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn after(&self, n: usize) -> Option<u8> {
        self.text.as_bytes().get(self.at + n).copied()
    }

    // Returns: How far into its line the reader is. (Only spaces and dashes stand before what it is asked of.)
    fn column(&self) -> i64 {
        let line = self.text.as_bytes()[..self.at]
            .iter()
            .rposition(|b| *b == b'\n');
        (self.at - line.map_or(0, |i| i + 1)) as i64
    }

    fn spaces(&mut self) {
        while self.peek() == Some(b' ') {
            self.at += 1;
        }
    }

    // Goes to what comes next, over spaces, comments and the ends of lines. Returns: Whether that is on another
    //   line (or nothing comes).
    fn skip(&mut self) -> bool {
        let mut crossed = false;
        loop {
            self.spaces();
            if self.peek() == Some(b'#') {
                let rest = &self.text.as_bytes()[self.at..];
                self.at += rest.iter().position(|b| *b == b'\n').unwrap_or(rest.len());
            }
            match self.peek() {
                Some(b'\n') => {
                    crossed = true;
                    self.at += 1;
                }
                None => return true,
                _ => return crossed,
            }
        }
    }

    // Goes past the end of a value to the next line that has something.
    fn ended(&mut self) -> Option<()> {
        // (A comment needs a space before it.)
        (blank(self.peek()) && self.skip()).then_some(())
    }

    fn dash(&self) -> bool {
        self.peek() == Some(b'-') && blank(self.after(1))
    }

    // Returns: Whether a ":" that ends a key comes, which it goes past.
    fn colon(&mut self) -> bool {
        let start = self.at;
        self.spaces();
        let found = self.peek() == Some(b':') && blank(self.after(1));
        self.at = if found { self.at + 1 } else { start };
        found
    }

    // Returns: The value that starts here, in the block that is at column ``parent``: a list, a mapping or an
    //   inline one; the reader is then at what comes after it.
    fn block(&mut self, parent: i64) -> Option<Value> {
        if self.dash() {
            return self.list(self.column());
        }
        if !matches!(self.peek()?, b'[' | b'{' | b'&' | b'*' | b'|' | b'>') {
            let start = self.at;
            if let Some(key) = self.key(false) {
                return self.map(key, start);
            }
            self.at = start;
        }
        self.value(parent, false)
    }

    // Returns: The value here that is not a block by itself, or what an anchor names; the reader is then at what
    //   comes after it. ``map``: it is a key's, whose list may start in the key's own column.
    fn value(&mut self, parent: i64, map: bool) -> Option<Value> {
        if self.peek()? != b'&' {
            let made = self.inline(parent)?;
            self.ended()?;
            return Some(made);
        }
        self.at += 1;
        let name = self.name()?;
        let crossed = self.skip();
        if self.peek().is_none() || matches!(self.peek(), Some(b'&' | b'*')) {
            return None;
        }
        let made = if !crossed {
            self.value(parent, map)?
        } else if self.column() > parent {
            self.block(parent)?
        } else if map && self.column() == parent && self.dash() {
            self.list(parent)?
        } else {
            return None;
        };
        // (One name for two things is a mistake.)
        let other = self.named.insert(name, made.clone());
        other.is_none().then_some(made)
    }

    // Returns: The key that starts here (``flow``: of a flow collection), its ":" behind the reader; None when this
    //   is no key.
    fn key(&mut self, flow: bool) -> Option<Value> {
        let start = self.at;
        let mut plain_merge = false;
        let key = match self.peek()? {
            b'"' | b'\'' => {
                let made = self.quoted()?;
                Value::Text(self.texts.one(&made))
            }
            _ => {
                let plain = self.line(flow)?;
                match plain {
                    "<<" => {
                        plain_merge = true;
                        MERGE
                    }
                    _ => self.resolved(plain)?,
                }
            }
        };
        let raw = &self.text[start..self.at];
        let sound = raw.len() < KEY && !raw.contains('\n');
        let known = matches!(key, Value::Text(_) | Value::Int(_)) || plain_merge;
        (sound && known && self.colon()).then_some(key)
    }

    fn list(&mut self, column: i64) -> Option<Value> {
        self.deeper()?;
        let mut all = Vec::new();
        loop {
            self.at += 1;
            let crossed = self.skip();
            let empty = crossed && (self.peek().is_none() || self.column() <= column);
            all.push(if empty {
                Value::Null
            } else {
                self.block(column)?
            });
            if self.peek().is_none() || self.column() < column {
                break;
            }
            if self.column() > column {
                return None;
            }
            if !self.dash() {
                break;
            }
        }
        self.deep -= 1;
        Some(Value::List(all.into()))
    }

    // Returns: The mapping whose first key, ``key``, started at ``start``.
    fn map(&mut self, key: Value, start: usize) -> Option<Value> {
        self.deeper()?;
        let behind = self.at;
        self.at = start;
        let column = self.column();
        self.at = behind;
        let (mut key, mut rows) = (key, Rows::default());
        loop {
            let value = if self.skip() {
                let here = self.column();
                if self.peek().is_none() || here < column || (here == column && !self.dash()) {
                    Value::Null
                } else if here == column {
                    self.list(column)?
                } else {
                    self.block(column)?
                }
            } else {
                self.value(column, true)?
            };
            rows.put(key, value)?;
            if self.peek().is_none() || self.column() < column {
                break;
            }
            if self.column() > column || self.dash() {
                return None;
            }
            key = self.key(false)?;
        }
        self.deep -= 1;
        Some(rows.map())
    }

    // Returns: What stands here that is no block: a scalar, a flow collection, an alias. The reader
    //   is then at its end.
    fn inline(&mut self, parent: i64) -> Option<Value> {
        match self.peek()? {
            b'*' => {
                self.at += 1;
                self.aliased = true;
                let name = self.name()?;
                self.named.get(name).cloned()
            }
            b'|' | b'>' => self.folded(parent),
            b'[' | b'{' => self.flow(),
            b'"' | b'\'' => {
                let made = self.quoted()?;
                Some(Value::Text(self.texts.one(&made)))
            }
            _ => self.plain(Some(parent)),
        }
    }

    // Returns: An anchor's name, which a space or the end of the line (in a flow collection its mark) ends.
    fn name(&mut self) -> Option<&'a str> {
        let rest = &self.text[self.at..];
        let sound = |b: u8| b.is_ascii_alphanumeric() || b == b'_' || b == b'-';
        let n = rest.bytes().take_while(|b| sound(*b)).count();
        self.at += n;
        let ends = blank(self.peek()) || matches!(self.peek(), Some(b',' | b']' | b'}'));
        (n > 0 && ends).then(|| &rest[..n])
    }

    fn deeper(&mut self) -> Option<()> {
        self.deep += 1;
        (self.deep < DEEPEST).then_some(())
    }

    fn flow(&mut self) -> Option<Value> {
        self.deeper()?;
        let map = self.peek()? == b'{';
        let end = if map { b'}' } else { b']' };
        self.at += 1;
        let (mut all, mut rows) = (Vec::new(), Rows::default());
        loop {
            self.skip();
            if self.peek()? == end {
                break;
            }
            if map {
                let key = self.key(true)?;
                self.skip();
                let value = match self.peek()? {
                    b',' | b'}' => Value::Null,
                    _ => self.item()?,
                };
                rows.put(key, value)?;
            } else {
                all.push(self.item()?);
            }
            // (A comment right behind an item, with no space before it, is PyYAML's to judge.)
            if self.peek() == Some(b'#') {
                return None;
            }
            self.skip();
            match self.peek()? {
                b',' => self.at += 1,
                b if b == end => break,
                _ => return None,
            }
        }
        self.at += 1;
        self.deep -= 1;
        Some(if map {
            rows.map()
        } else {
            Value::List(all.into())
        })
    }

    // Returns: An item of a flow collection.
    fn item(&mut self) -> Option<Value> {
        match self.peek()? {
            b'[' | b'{' => self.flow(),
            b'*' | b'"' | b'\'' => self.inline(0),
            b'&' => {
                self.at += 1;
                let name = self.name()?;
                self.skip();
                if self.peek() == Some(b'*') {
                    return None;
                }
                let made = self.item()?;
                let other = self.named.insert(name, made.clone());
                other.is_none().then_some(made)
            }
            _ => self.plain(None),
        }
    }

    // Returns: The plain text here to the end of its line, or what ends it before that (": ", " #", and within a
    //   flow collection its marks), None when none can start here.
    fn line(&mut self, flow: bool) -> Option<&'a str> {
        let (first, next) = (self.peek()?, self.after(1));
        let sound = match first {
            b'-' | b'?' | b':' if blank(next) => false,
            b'-' => !flow || !next.is_some_and(|b| b",[]{}".contains(&b)),
            b'?' | b':' => !flow,
            _ => !b",[]{}#&*!|>'\"%@`".contains(&first),
        };
        if !sound {
            return None;
        }
        self.more(flow)
    }

    // Returns: The same, of a line that goes on with a text already started.
    fn more(&mut self, flow: bool) -> Option<&'a str> {
        let (start, bytes) = (self.at, self.text.as_bytes());
        let mut end = start;
        while let Some(b) = self.peek() {
            match b {
                b'\n' => break,
                b' ' => {
                    self.at += 1;
                    if self.peek() == Some(b'#') {
                        break;
                    }
                    continue;
                }
                b':' if blank(self.after(1)) => break,
                b':' if flow && b",?[]{}".contains(&bytes[self.at + 1]) => return None,
                b'?' if flow => return None,
                b',' | b'[' | b']' | b'{' | b'}' if flow => break,
                _ => {}
            }
            self.at += 1;
            end = self.at;
        }
        self.at = end;
        Some(&self.text[start..end])
    }

    // Returns: The plain scalar here, over as many lines as it has: those further in than column ``parent``, or
    //   in a flow collection (None) any.
    fn plain(&mut self, parent: Option<i64>) -> Option<Value> {
        let flow = parent.is_none();
        let first = self.line(flow)?;
        let mut whole = String::new();
        loop {
            let end = self.at;
            self.spaces();
            let mut breaks = 0;
            while self.peek() == Some(b'\n') {
                breaks += 1;
                self.at += 1;
                self.spaces();
            }
            let on = match self.peek() {
                None | Some(b'#') => false,
                Some(b':') if blank(self.after(1)) => return None,
                Some(b',' | b'[' | b']' | b'{' | b'}') if flow => false,
                _ => breaks > 0 && parent.is_none_or(|p| self.column() > p),
            };
            if !on {
                self.at = end;
                break;
            }
            if whole.is_empty() {
                whole.push_str(first);
            }
            if breaks == 1 {
                whole.push(' ');
            } else {
                (1..breaks).for_each(|_| whole.push('\n'));
            }
            let more = self.more(flow)?;
            whole.push_str(more);
        }
        if self.colon() {
            return None;
        }
        // (A date and its time may be on two lines.)
        self.resolved(if whole.is_empty() { first } else { &whole })
    }

    // Returns: What plain text ``text``, its lines joined, stands for: nothing, true or false, a number, or itself.
    fn resolved(&mut self, text: &str) -> Option<Value> {
        let own = |r: &mut Self| Some(Value::Text(r.texts.one(text)));
        match text {
            "~" | "null" | "Null" | "NULL" => return Some(Value::Null),
            "yes" | "Yes" | "YES" | "true" | "True" | "TRUE" | "on" | "On" | "ON" => {
                return Some(Value::Bool(true));
            }
            "no" | "No" | "NO" | "false" | "False" | "FALSE" | "off" | "Off" | "OFF" => {
                return Some(Value::Bool(false));
            }
            "<<" | "=" => return None,
            _ => {}
        }
        let size = text.strip_prefix(['-', '+']).unwrap_or(text);
        let b = size.as_bytes();
        if !matches!(b.first(), Some(b'0'..=b'9' | b'.')) {
            return own(self);
        }
        let all = |known: &[u8]| b.iter().all(|c| c.is_ascii_digit() || known.contains(c));
        if all(b"") && (b[0] != b'0' || b.len() == 1) {
            return text.parse().ok().map(Value::Int);
        }
        let date = b.len() > 5 && b[..4].iter().all(u8::is_ascii_digit) && b[4] == b'-';
        let small = size.to_ascii_lowercase();
        if (all(b"_.:") && (b.contains(&b'_') || b.contains(&b':')))
            || (b[0] == b'0' && all(b""))
            || (date && b[5].is_ascii_digit())
            || (small.starts_with("0x")
                && small[2..]
                    .bytes()
                    .all(|c| c.is_ascii_hexdigit() || c == b'_'))
            || (small.starts_with("0b") && small[2..].bytes().all(|c| b"01_".contains(&c)))
            || small == ".inf"
            || small == ".nan"
        {
            return None;
        }
        let (whole, rest) = size.split_once('.').unwrap_or((size, "x"));
        let (part, power) = rest.split_at(rest.find(['e', 'E']).unwrap_or(rest.len()));
        let digits = |t: &str| t.bytes().all(|c| c.is_ascii_digit());
        let signed = |t: &str| {
            let n = t[1..].strip_prefix(['-', '+']);
            n.is_some_and(|n| !n.is_empty() && digits(n))
        };
        // (".5" is a number, "-.5" a text.)
        let number = digits(whole)
            && digits(part)
            && !(whole.is_empty() && (part.is_empty() || size != text))
            && (power.is_empty() || signed(power));
        if number {
            // (An "_" in it, which YAML reads over, was sent on above or makes it a text.)
            return text.parse().ok().map(Value::Float);
        }
        if b.contains(&b'_') && all(b"_.eE+-") {
            return None;
        }
        own(self)
    }

    // Returns: The text in quotes here.
    fn quoted(&mut self) -> Option<String> {
        let quote = self.peek()?;
        self.at += 1;
        let mut out = String::new();
        loop {
            let rest = &self.text[self.at..];
            let n = rest.find(['\'', '"', '\\', ' ', '\n'])?;
            out.push_str(&rest[..n]);
            self.at += n;
            match self.peek()? {
                b' ' | b'\n' => {
                    let start = self.at;
                    self.spaces();
                    let mut breaks = 0;
                    if self.peek() != Some(b'\n') {
                        out.push_str(&self.text[start..self.at]);
                        continue;
                    }
                    while self.peek() == Some(b'\n') {
                        breaks += 1;
                        self.at += 1;
                        self.spaces();
                    }
                    if breaks == 1 {
                        out.push(' ');
                    }
                    (1..breaks).for_each(|_| out.push('\n'));
                }
                b'\\' if quote == b'"' => {
                    let c = self.after(1)?;
                    self.at += 2;
                    let wide = match c {
                        b'x' => 2,
                        b'u' => 4,
                        b'U' => 8,
                        _ => 0,
                    };
                    out.push(match c {
                        b'n' => '\n',
                        b't' => '\t',
                        b'r' => '\r',
                        b'0' => '\0',
                        b'e' => '\x1b',
                        b'"' | b'\\' | b'/' | b' ' => c as char,
                        _ if wide > 0 => {
                            let hex = self.text.get(self.at..self.at + wide)?;
                            if !hex.bytes().all(|b| b.is_ascii_hexdigit()) {
                                return None;
                            }
                            self.at += wide;
                            char::from_u32(u32::from_str_radix(hex, 16).ok()?)?
                        }
                        _ => return None,
                    });
                }
                b if b == quote => {
                    self.at += 1;
                    if quote == b'"' || self.peek() != Some(b'\'') {
                        return Some(out);
                    }
                    self.at += 1;
                    out.push('\'');
                }
                b => {
                    out.push(b as char);
                    self.at += 1;
                }
            }
        }
    }

    // Returns: The text of the lines under ">" (folded) or "|" (as they are), without its last line end for ">-"
    //   and "|-".
    fn folded(&mut self, parent: i64) -> Option<Value> {
        let kept = self.peek()? == b'|';
        self.at += 1;
        let cut = self.peek() == Some(b'-');
        self.at += usize::from(cut);
        self.spaces();
        if self.peek()? != b'\n' {
            return None;
        }
        self.at += 1;
        let (mut out, mut indent) = (String::new(), 0);
        let mut empty = self.empty(&mut indent, parent);
        let (mut broke, mut was_blank) = (false, false);
        while self.peek().is_some() && self.column() == indent {
            let is_blank = self.peek() == Some(b' ');
            if broke && (kept || was_blank || is_blank) {
                out.push('\n');
            } else if broke && empty == 0 {
                out.push(' ');
            }
            (0..empty).for_each(|_| out.push('\n'));
            was_blank = is_blank;
            let rest = &self.text[self.at..];
            let n = rest.find('\n');
            out.push_str(&rest[..n.unwrap_or(rest.len())]);
            self.at += n.map_or(rest.len(), |n| n + 1);
            broke = n.is_some();
            empty = self.empty(&mut indent, parent);
        }
        if broke && !cut {
            out.push('\n');
        }
        // (The caller looks for the end of the line, which is behind the reader already.)
        self.at = self.text[..self.at].rfind('\n').unwrap_or(self.at);
        Some(Value::Text(self.texts.one(&out)))
    }

    // Goes over the empty lines of such a text and into the next one's ``indent`` (0: found here). Returns: How
    //   many there were.
    fn empty(&mut self, indent: &mut i64, parent: i64) -> usize {
        let (mut n, mut most) = (0, 0);
        loop {
            while self.peek() == Some(b' ') && (*indent == 0 || self.column() < *indent) {
                self.at += 1;
            }
            most = most.max(self.column());
            if self.peek() != Some(b'\n') {
                break;
            }
            n += 1;
            self.at += 1;
        }
        if *indent == 0 {
            *indent = most.max(parent + 1).max(1);
        }
        n
    }
}

// The key "<<", whose value's rows are the mapping's own unless it says otherwise.
const MERGE: Value = Value::Null;

// A mapping being read: its own rows, and those it takes from others.
#[derive(Default)]
struct Rows {
    own: Vec<(Value, Value)>,
    taken: Vec<(Value, Value)>,
}

impl Rows {
    fn put(&mut self, key: Value, value: Value) -> Option<()> {
        if !matches!(key, Value::Null) {
            put(&mut self.own, key, value);
            return Some(());
        }
        // (Which of two rows with one key stands, where several mappings are taken from or a key is one letter
        // or digit, is PyYAML's own affair.)
        let from = value.map()?;
        let letter = |k: &Value| match k {
            Value::Int(n) => (0..10).contains(n),
            k => k.text().is_some_and(|k| k.chars().count() < 2),
        };
        if !self.taken.is_empty() || from.iter().any(|(k, _)| letter(k)) {
            return None;
        }
        self.taken = from.to_vec();
        Some(())
    }

    fn map(mut self) -> Value {
        if self.taken.is_empty() {
            return Value::Map(self.own.into());
        }
        for (k, v) in self.own {
            put(&mut self.taken, k, v);
        }
        Value::Map(self.taken.into())
    }
}

// Puts ``key`` into ``rows``: in its first place when it is there already, as Python's dict has it.
fn put(rows: &mut Vec<(Value, Value)>, key: Value, value: Value) {
    let same = |k: &Value| match (k, &key) {
        (Value::Text(a), Value::Text(b)) => a == b,
        (Value::Int(a), Value::Int(b)) => a == b,
        _ => false,
    };
    match rows.iter_mut().find(|(k, _)| same(k)) {
        Some(row) => row.1 = value,
        None => rows.push((key, value)),
    }
}
