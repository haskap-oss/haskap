// harness/platform/shared/native/src/html.rs
// Purpose: Reads a page's HTML as Python's own html.parser does (its reading of broken markup included), one tag and
//   one piece of text after the other, for the readers that make something of them.
// Used by: providers/fetch.rs.

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::LazyLock;

use memchr::{memchr, memmem};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use regex::{Captures, Regex};

use crate::py::is_space;

// A tag's attributes in their order: name, and value where it has one.
pub type Attrs<'a> = [(String, Option<Cow<'a, str>>)];

// What a reader makes of a page. Text comes with its character references resolved.
pub trait Reader {
    fn start(&mut self, tag: &str, attrs: &Attrs<'_>);
    fn end(&mut self, tag: &str);
    fn data(&mut self, text: &str);
}

// ---- character references

// The names HTML has for characters ("amp;", "amp"), as Python's html.entities.html5 has them.
pub struct Names(HashMap<String, String>);

impl Names {
    pub fn get(py: Python<'_>) -> PyResult<&'static Names> {
        static NAMES: PyOnceLock<Names> = PyOnceLock::new();
        NAMES.get_or_try_init(py, || {
            let table = py.import("html.entities")?.getattr("html5")?;
            Ok(Names(table.extract()?))
        })
    }

    // Returns: What the character reference ``name`` (without its "&") stands for.
    fn meant(&self, name: &str) -> String {
        if let Some(number) = name.strip_prefix('#') {
            let number = number.trim_end_matches(';');
            let read = match number.strip_prefix(['x', 'X']) {
                Some(hex) => u32::from_str_radix(hex, 16),
                None => number.parse(),
            };
            // (One too long to read is no character.)
            return numbered(read.unwrap_or(u32::MAX));
        }
        if let Some(known) = self.0.get(name) {
            return known.clone();
        }
        // The longest name it begins with (of two letters or more).
        for (at, _) in name.char_indices().skip(2).collect::<Vec<_>>().iter().rev() {
            if let Some(known) = self.0.get(&name[..*at]) {
                return format!("{known}{}", &name[*at..]);
            }
        }
        format!("&{name}")
    }

    // Returns: ``text`` with its character references resolved (Python's html.unescape).
    pub fn plain<'a>(&self, text: &'a str) -> Cow<'a, str> {
        static REFERENCE: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new("&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\\t\\n\\x0c <&#;]{1,32};?)")
                .expect("a pattern of this file")
        });
        if memchr(b'&', text.as_bytes()).is_none() {
            return Cow::Borrowed(text);
        }
        REFERENCE.replace_all(text, |found: &Captures<'_>| self.meant(&found[1]))
    }
}

// What the numbers 0x80 to 0x9F stand for in a page: the characters Windows has there.
const WINDOWS: [char; 32] = [
    '\u{20ac}', '\u{81}', '\u{201a}', '\u{192}', '\u{201e}', '\u{2026}', '\u{2020}', '\u{2021}',
    '\u{2c6}', '\u{2030}', '\u{160}', '\u{2039}', '\u{152}', '\u{8d}', '\u{17d}', '\u{8f}',
    '\u{90}', '\u{2018}', '\u{2019}', '\u{201c}', '\u{201d}', '\u{2022}', '\u{2013}', '\u{2014}',
    '\u{2dc}', '\u{2122}', '\u{161}', '\u{203a}', '\u{153}', '\u{9d}', '\u{17e}', '\u{178}',
];

fn numbered(number: u32) -> String {
    match number {
        0x80..=0x9f => WINDOWS[(number - 0x80) as usize].into(),
        0x01..=0x08 | 0x0b | 0x0e..=0x1f | 0x7f | 0xfdd0..=0xfdef => String::new(),
        _ => match char::from_u32(number) {
            None | Some('\0') => '\u{fffd}'.into(),
            Some(_) if number & 0xfffe == 0xfffe => String::new(),
            Some(c) => c.into(),
        },
    }
}

// ---- tags

fn is_blank(b: u8) -> bool {
    matches!(b, b'\t' | b'\n' | b'\r' | b'\x0c' | b' ')
}

// Returns: Where the bytes from ``at`` on that ``is`` names end.
fn run(page: &[u8], at: usize, is: impl Fn(u8) -> bool) -> usize {
    page[at..]
        .iter()
        .position(|b| !is(*b))
        .map_or(page.len(), |n| at + n)
}

fn is_letter(page: &[u8], at: usize) -> bool {
    page.get(at).is_some_and(u8::is_ascii_alphabetic)
}

fn tag_name_end(page: &[u8], at: usize) -> usize {
    run(page, at, |b| !is_blank(b) && b != b'/' && b != b'>')
}

// One attribute from ``at`` on: where its name ends, where its value (with its quotes) is, and where both end.
struct Attribute {
    name: usize,
    value: Option<(usize, usize)>,
}

impl Attribute {
    fn end(&self) -> usize {
        self.value.map_or(self.name, |(_, end)| end)
    }
}

// Returns: The attribute that begins at ``at``, None when none does.
fn attribute(page: &[u8], at: usize) -> Option<Attribute> {
    let before = page[at - 1];
    if !(is_blank(before) || matches!(before, b'\'' | b'"' | b'/')) {
        return None;
    }
    let first = *page.get(at)?;
    if is_blank(first) || first == b'/' || first == b'>' {
        return None;
    }
    let name = run(page, at + 1, |b| {
        !is_blank(b) && !matches!(b, b'/' | b'=' | b'>')
    });
    let sign = run(page, name, is_blank);
    if page.get(sign) != Some(&b'=') {
        return Some(Attribute { name, value: None });
    }
    let start = run(page, sign + 1, is_blank);
    let value = match page.get(start) {
        Some(quote @ (b'\'' | b'"')) => match memchr(*quote, &page[start + 1..]) {
            Some(close) => Some((start, start + close + 2)),
            // A quotation mark that is never closed begins a name of its own after a blank, and is part of
            // nothing without one.
            None if start > sign + 1 => Some((start - 1, start - 1)),
            None => None,
        },
        _ => Some((start, run(page, start, |b| !is_blank(b) && b != b'>'))),
    };
    Some(Attribute { name, value })
}

// Returns: Where the tag whose name begins at ``at`` ends (after its ">"), None when it does not.
fn tag_end(page: &[u8], at: usize) -> Option<usize> {
    let mut at = run(page, tag_name_end(page, at), |b| is_blank(b) || b == b'/');
    while let Some(found) = attribute(page, at) {
        at = run(page, found.end(), |b| is_blank(b) || b == b'/');
    }
    (page.get(at) == Some(&b'>')).then_some(at + 1)
}

// Returns: Where the blanks and slashes from ``at`` on end; a slash before ">" is not one of them.
fn between(page: &[u8], mut at: usize) -> usize {
    while let Some(b) = page.get(at) {
        if !(is_blank(*b) || (*b == b'/' && page.get(at + 1) != Some(&b'>'))) {
            break;
        }
        at += 1;
    }
    at
}

// How the text within an element is read: as it is, or with its character references resolved. Either ends only at
// the element's own end tag.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Within {
    Raw,
    Text,
}

struct Parser<'a, 'r, R> {
    page: &'a str,
    names: &'a Names,
    reader: &'r mut R,
    within: Option<(String, Within)>,
}

// Reads ``page``, giving ``reader`` each tag and text in turn.
pub fn read<R: Reader>(page: &str, names: &Names, reader: &mut R) {
    let mut parser = Parser {
        page,
        names,
        reader,
        within: None,
    };
    let mut at = 0;
    while at < page.len() {
        at = parser.next(at);
    }
}

impl<R: Reader> Parser<'_, '_, R> {
    fn said(&mut self, from: usize, to: usize) {
        if from >= to {
            return;
        }
        let text = &self.page[from..to];
        if matches!(self.within, Some((_, Within::Raw))) {
            self.reader.data(text);
        } else {
            self.reader.data(&self.names.plain(text));
        }
    }

    // Returns: Where the text from ``from`` on ends: at the next "<", or at the end tag of the element it is in.
    fn text_end(&self, from: usize) -> usize {
        let page = self.page.as_bytes();
        let Some((element, _)) = &self.within else {
            return memchr(b'<', &page[from..]).map_or(page.len(), |n| from + n);
        };
        if element == "plaintext" {
            return page.len();
        }
        for found in memmem::find_iter(&page[from..], b"</") {
            let name = from + found + 2;
            let end = name + element.len();
            if page
                .get(name..end)
                .is_some_and(|n| n.eq_ignore_ascii_case(element.as_bytes()))
                && page
                    .get(end)
                    .is_some_and(|b| is_blank(*b) || matches!(b, b'/' | b'>'))
            {
                return from + found;
            }
        }
        page.len()
    }

    // Reads the text from ``at`` on and what follows it. Returns: Where to go on.
    fn next(&mut self, at: usize) -> usize {
        let page = self.page.as_bytes();
        let from = self.text_end(at);
        self.said(at, from);
        let rest = &page[from..];
        if rest.is_empty() {
            return from;
        }
        let closed =
            |from: usize| memchr(b'>', page.get(from..).unwrap_or_default()).map(|n| from + n);
        let end = if is_letter(page, from + 1) {
            self.start_tag(from)
        } else if rest.starts_with(b"</") {
            if is_letter(page, from + 2) {
                self.end_tag(from)
            } else if rest.len() == 2 {
                self.reader.data("</");
                None
            } else {
                closed(from + 2).map(|end| end + 1)
            }
        } else if rest.starts_with(b"<!--") {
            comment_end(page, from + 4)
        } else if rest.starts_with(b"<![CDATA[") {
            memmem::find(&rest[9..], b"]]>").map(|n| from + 9 + n + 3)
        } else if rest.starts_with(b"<!") || rest.starts_with(b"<?") {
            let doctype = rest
                .get(..9)
                .is_some_and(|b| b.eq_ignore_ascii_case(b"<!doctype"));
            closed(from + if doctype { 9 } else { 2 }).map(|end| end + 1)
        } else {
            self.reader.data("<");
            Some(from + 1)
        };
        // (What never ends is left out, with everything after it.)
        end.unwrap_or(page.len())
    }

    fn start_tag(&mut self, from: usize) -> Option<usize> {
        let page = self.page.as_bytes();
        let end = tag_end(page, from + 1)?;
        let name = tag_name_end(page, from + 1);
        let tag = self.page[from + 1..name].to_lowercase();
        let mut attrs = Vec::new();
        let mut at = between(page, name);
        while at < end
            && let Some(found) = attribute(page, at)
        {
            let value = found.value.map(|(start, end)| {
                let raw = &self.page[start..end];
                let bare = match page[start..end] {
                    [first @ (b'\'' | b'"'), .., last] if first == last => &raw[1..raw.len() - 1],
                    _ => raw,
                };
                self.names.plain(bare)
            });
            attrs.push((self.page[at..found.name].to_lowercase(), value));
            at = between(page, found.end());
        }
        match self.page[at.min(end)..end].trim_matches(is_space) {
            "/>" => {
                self.reader.start(&tag, &attrs);
                self.reader.end(&tag);
            }
            ">" => {
                self.reader.start(&tag, &attrs);
                self.within = match tag.as_str() {
                    "script" | "style" | "xmp" | "iframe" | "noembed" | "noframes"
                    | "plaintext" => Some((tag, Within::Raw)),
                    "textarea" | "title" => Some((tag, Within::Text)),
                    _ => self.within.take(),
                };
            }
            _ => self.reader.data(&self.page[from..end]),
        }
        Some(end)
    }

    fn end_tag(&mut self, from: usize) -> Option<usize> {
        let page = self.page.as_bytes();
        let end = tag_end(page, from + 2)?;
        let tag = self.page[from + 2..tag_name_end(page, from + 2)].to_lowercase();
        self.reader.end(&tag);
        self.within = None;
        Some(end)
    }
}

// Returns: Where the comment whose text begins at ``at`` ends.
fn comment_end(page: &[u8], at: usize) -> Option<usize> {
    let text = &page[at..];
    let mut from = 0;
    while let Some(found) = memmem::find(&text[from..], b"--") {
        from += found;
        match text[from + 2..] {
            [b'>', ..] => return Some(at + from + 3),
            [b'!', b'>', ..] => return Some(at + from + 4),
            _ => from += 1,
        }
    }
    match text {
        [b'>', ..] => Some(at + 1),
        [b'-', b'>', ..] => Some(at + 2),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Told(String);

    impl Reader for Told {
        fn start(&mut self, tag: &str, attrs: &Attrs<'_>) {
            self.0.push_str(&format!("<{tag}{attrs:?}>"));
        }
        fn end(&mut self, tag: &str) {
            self.0.push_str(&format!("</{tag}>"));
        }
        fn data(&mut self, text: &str) {
            self.0.push_str(&format!("{text:?}"));
        }
    }

    fn told(page: &str) -> String {
        let names = Names(
            [("amp;", "&"), ("amp", "&")]
                .map(|(k, v)| (k.into(), v.into()))
                .into(),
        );
        let mut out = Told::default();
        read(page, &names, &mut out);
        out.0
    }

    #[test]
    fn tags_and_texts_come_in_turn() {
        assert_eq!(told("a &amp; b<BR/>"), "\"a & b\"<br[]></br>");
        assert_eq!(
            told("<a HREF='x&amp;y' b c=1/2>t</a >"),
            "<a[(\"href\", Some(\"x&y\")), (\"b\", None), (\"c\", Some(\"1/2\"))]>\"t\"</a>"
        );
    }

    #[test]
    fn a_script_ends_at_its_own_end_tag_alone() {
        assert_eq!(
            told("<script>a<b>&amp;</scripts></SCRIPT>c"),
            "<script[]>\"a<b>&amp;</scripts>\"</script>\"c\""
        );
    }

    #[test]
    fn comments_and_unfinished_markup_say_nothing() {
        for page in [
            "<!-- a > b ---><!DOCTYPE html><?x?><![CDATA[a>b]]>",
            "<!-->",
            "<a href='x",
            "</a",
            "<!--",
        ] {
            assert_eq!(told(page), "", "{page}");
        }
        assert_eq!(told("1 < 2 </"), "\"1 \"\"<\"\" 2 \"\"</\"");
    }

    #[test]
    fn odd_references_are_read_as_browsers_do() {
        assert_eq!(
            told("&#128;&#0;&#x110000;&#1;&#99999999999;&ampx;&nope;"),
            "\"\u{20ac}\u{fffd}\u{fffd}\u{fffd}&x;&nope;\""
        );
    }
}
