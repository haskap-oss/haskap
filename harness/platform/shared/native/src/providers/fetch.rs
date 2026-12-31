// harness/platform/shared/native/src/providers/fetch.rs
// Purpose: A fetched page's text as a person would read it, plain or with its links, headings and code as Markdown.
// Used by: harness/providers/search/fetch.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;

use crate::html::{self, Attrs, Names, Reader};
use crate::py::{is_space, str_of, words};

const DROP: &[&str] = &["script", "style", "noscript", "template"];
const PARAGRAPH: &[&str] = &[
    "address",
    "article",
    "aside",
    "blockquote",
    "caption",
    "dl",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
];
const LINE: &[&str] = &["br", "dd", "div", "dt", "li", "tr"];
const HEADINGS: &[&str] = &["h1", "h2", "h3", "h4", "h5", "h6"];
// The longest address a link keeps: a page past it could not be asked for either
// (harness/entries/search_service.py, _fetch); it is data in the shape of an address.
const MAX_LINK: usize = 2000;

// The breaks between paragraphs and between lines: marked while the page is read and settled at the end, so a list
// item's end and the next one's start make one line break, not two.
const P: &str = "\0P";
const L: &str = "\0L";

fn is_break(part: &str) -> bool {
    part == P || part == L
}

fn is_heading_mark(part: &str) -> bool {
    part.strip_suffix(' ')
        .is_some_and(|marks| matches!(marks.len(), 1..=6) && marks.bytes().all(|b| b == b'#'))
}

// Returns: Whether a line's text begins after ``part``.
fn is_fresh(part: &str) -> bool {
    is_break(part) || part == "- " || is_heading_mark(part)
}

// Returns: ``text`` with each run of white space as one space.
fn collapsed(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut blank = false;
    for c in text.chars() {
        if !is_space(c) {
            out.push(c);
        } else if !blank {
            out.push(' ');
        }
        blank = is_space(c);
    }
    out
}

fn joined_words(text: &str) -> String {
    words(text).collect::<Vec<_>>().join(" ")
}

// The text a person would read: nothing of a script, style, noscript or template, paragraphs apart, list items
// and rows on their own lines, preformatted text as it was, and the first title kept apart.
#[derive(Default)]
struct Readable {
    parts: Vec<String>,
    title: String,
    dropped: u32,
    pre: u32,
    in_title: bool,
    titled: bool,
}

impl Readable {
    fn part(&mut self, part: &str) {
        self.parts.push(part.into());
    }

    fn broken(&mut self, tag: &str) {
        if PARAGRAPH.contains(&tag) {
            self.part(P);
        } else if LINE.contains(&tag) {
            self.part(L);
        }
    }

    fn text(&self) -> String {
        static BREAKS: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new("[ \t]*\0[PL](?:[ \t]*\0[PL])*").expect("a pattern of this file")
        });
        static TRAILING: LazyLock<Regex> =
            LazyLock::new(|| Regex::new("[ \t]+\n").expect("a pattern of this file"));
        static EMPTY: LazyLock<Regex> =
            LazyLock::new(|| Regex::new("\n{3,}").expect("a pattern of this file"));
        let text = self.parts.concat();
        let text = BREAKS.replace_all(
            &text,
            |found: &regex::Captures<'_>| {
                if found[0].contains(P) { "\n\n" } else { "\n" }
            },
        );
        let text = TRAILING.replace_all(&text, "\n");
        let text = EMPTY.replace_all(&text, "\n\n");
        text.trim_matches(is_space).into()
    }
}

impl Reader for Readable {
    fn start(&mut self, tag: &str, _attrs: &Attrs<'_>) {
        if DROP.contains(&tag) {
            self.dropped += 1;
        } else if tag == "title" && !self.titled {
            self.in_title = true;
        } else if self.dropped == 0 {
            self.broken(tag);
            match tag {
                "td" | "th" if self.parts.last().is_some_and(|last| !is_break(last)) => {
                    self.part(" ");
                }
                "pre" => self.pre += 1,
                "li" => self.part("- "),
                _ => {}
            }
        }
    }

    fn end(&mut self, tag: &str) {
        if DROP.contains(&tag) {
            self.dropped = self.dropped.saturating_sub(1);
        } else if tag == "title" && self.in_title {
            (self.in_title, self.titled) = (false, true);
        } else if self.dropped == 0 {
            if tag == "pre" {
                self.pre = self.pre.saturating_sub(1);
            }
            if tag != "br" {
                self.broken(tag);
            }
        }
    }

    fn data(&mut self, text: &str) {
        if self.dropped > 0 {
            return;
        }
        let mut text = text.replace('\0', "");
        if self.in_title {
            self.title.push_str(&text);
            return;
        }
        if self.pre == 0 {
            text = collapsed(&text);
            if self.parts.last().is_none_or(|last| is_fresh(last)) {
                text = text.trim_start_matches(is_space).into();
            }
        }
        if !text.is_empty() {
            self.parts.push(text);
        }
    }
}

// Links and marked words not closed yet: the tag, the part each begins at, and its address.
struct Open {
    tag: String,
    start: usize,
    address: String,
}

// The same text with what its markup says, as Markdown: each link's address (whole, whatever the page wrote),
// headings, code, bold and italic. A link with no words (an icon) is left out; one within the page, or to no page
// (a script; a mail address's is kept), is its words alone.
struct Marked<J> {
    plain: Readable,
    base: String,
    open: Vec<Open>,
    // How many of each tag are open.
    counts: HashMap<String, usize>,
    // How much has been read again to put marks around it: a page made to take forever is marked up to MOST_WORK.
    work: usize,
    // Returns: The address a link leads to from the page at the first, with its scheme; None when it cannot be read.
    join: J,
}

const MOST_WORK: usize = 200_000_000;

fn mark_of(tag: &str) -> Option<&'static str> {
    match tag {
        "strong" | "b" => Some("**"),
        "em" | "i" => Some("*"),
        "code" => Some("`"),
        _ => None,
    }
}

// Returns: Attribute ``name``'s value, "" without one. (Of two, the last counts.)
fn value<'a>(attrs: &'a Attrs<'_>, name: &str) -> &'a str {
    let found = attrs.iter().rev().find(|(key, _)| key == name);
    found.and_then(|(_, value)| value.as_deref()).unwrap_or("")
}

impl<J: FnMut(&str, &str) -> Option<(String, String)>> Marked<J> {
    // Returns: ``href`` as a whole address, "" for one that leads to no page.
    fn address(&mut self, href: &str) -> String {
        let href: String = words(href).collect();
        match (self.join)(&self.base, &href) {
            Some((to, scheme))
                if matches!(scheme.as_str(), "http" | "https" | "mailto")
                    && to.chars().count() <= MAX_LINK =>
            {
                to.replace('(', "%28").replace(')', "%29")
            }
            _ => String::new(),
        }
    }

    // Returns: Where the last open ``tag`` is. (Only looked for when there is one: most ends of a hostile page end
    //   nothing.)
    fn last_open(&self, tag: &str) -> Option<usize> {
        (*self.counts.get(tag)? > 0)
            .then(|| self.open.iter().rposition(|open| open.tag == tag))
            .flatten()
    }

    // Puts the marks of the last open ``tag`` around the words since.
    fn ended(&mut self, tag: &str) {
        let Some(at) = self.last_open(tag) else {
            return;
        };
        // (Tags closed out of order: those within it mark nothing.)
        let mut closed = self.open.split_off(at);
        for one in &closed {
            if let Some(count) = self.counts.get_mut(&one.tag) {
                *count -= 1;
            }
        }
        let Open { start, address, .. } = closed.swap_remove(0);
        let start = start.min(self.plain.parts.len());
        let parts = &self.plain.parts[start..];
        if self.work > MOST_WORK {
            return;
        }
        self.work += parts.iter().map(|part| part.len() + 1).sum::<usize>();
        let broken = parts.iter().any(|part| is_break(part));
        let whole = parts.concat();
        let new = if let Some(mark) = mark_of(tag) {
            let words = whole.trim_matches(is_space);
            if broken || words.is_empty() {
                return;
            }
            format!("{mark}{words}{mark}")
        } else {
            let spaced = parts
                .iter()
                .map(|part| if is_fresh(part) { " " } else { part });
            let words = joined_words(&spaced.collect::<String>());
            let within = matches!(
                address.trim_matches(is_space).chars().next(),
                None | Some('#')
            );
            let to = if within {
                String::new()
            } else {
                self.address(&address)
            };
            if to.is_empty() || (words.is_empty() && !broken) {
                return;
            }
            // (Around several blocks, as a card is: one line, in their place.)
            if words.is_empty() {
                String::new()
            } else {
                format!("[{words}]({to})")
            }
        };
        let blank = |end: Option<char>| end.is_some_and(is_space).then(|| " ".to_owned());
        let (lead, trail) = (
            blank(whole.chars().next()),
            blank(whole.chars().next_back()),
        );
        self.plain.parts.truncate(start);
        self.plain.parts.extend(lead);
        self.plain
            .parts
            .extend(Some(new).filter(|new| !new.is_empty()));
        self.plain.parts.extend(trail);
    }
}

impl<J: FnMut(&str, &str) -> Option<(String, String)>> Reader for Marked<J> {
    fn start(&mut self, tag: &str, attrs: &Attrs<'_>) {
        let href = value(attrs, "href");
        if tag == "base" && !href.is_empty() {
            let base = self.address(href);
            if !base.is_empty() {
                self.base = base;
            }
        }
        if tag == "a" {
            // (One that was never closed ends where the next begins.)
            self.ended("a");
        }
        self.plain.start(tag, attrs);
        if self.plain.dropped > 0 || self.plain.in_title {
            return;
        }
        if HEADINGS.contains(&tag) {
            let level = usize::from(tag.as_bytes()[1] - b'0');
            self.plain.parts.push("#".repeat(level) + " ");
        } else if tag == "pre" {
            self.plain.part("```\n");
        } else if tag == "img" && self.counts.get("a").is_some_and(|n| *n > 0) {
            // (A picture that is a link says what it is by its other words.)
            let says = value(attrs, "alt").replace('\0', "");
            self.plain.parts.push(joined_words(&says));
        } else if self.plain.pre == 0 && (tag == "a" || mark_of(tag).is_some()) {
            *self.counts.entry(tag.into()).or_default() += 1;
            self.open.push(Open {
                tag: tag.into(),
                start: self.plain.parts.len(),
                address: href.into(),
            });
        }
    }

    fn end(&mut self, tag: &str) {
        if self.plain.dropped == 0 && !self.plain.in_title {
            if tag == "a" || mark_of(tag).is_some() {
                self.ended(tag);
            } else if tag == "pre" && self.plain.pre > 0 {
                self.plain.part("\n```");
            } else if HEADINGS.contains(&tag)
                && self
                    .plain
                    .parts
                    .last()
                    .is_some_and(|last| is_heading_mark(last))
            {
                // (An empty heading.)
                self.plain.parts.pop();
            }
        }
        self.plain.end(tag);
    }

    fn data(&mut self, text: &str) {
        self.plain.data(text);
    }
}

// Returns: (the readable text, the title) of the HTML page ``page``.
#[pyfunction]
fn readable(py: Python<'_>, page: &Bound<'_, PyAny>) -> PyResult<(String, String)> {
    let page = &str_of(page)?;
    let names = Names::get(py)?;
    Ok(py.detach(|| {
        let mut reader = Readable::default();
        html::read(page, names, &mut reader);
        let title = collapsed(&reader.title).trim_matches(is_space).into();
        (reader.text(), title)
    }))
}

// Returns: The text of the HTML page ``page``, which came from the address ``base``, as Markdown.
#[pyfunction]
fn marked(py: Python<'_>, page: &Bound<'_, PyAny>, base: String) -> PyResult<String> {
    let page = &str_of(page)?;
    let names = Names::get(py)?;
    let urls = py.import("urllib.parse")?;
    let (urljoin, urlsplit) = (
        urls.getattr("urljoin")?.unbind(),
        urls.getattr("urlsplit")?.unbind(),
    );
    let mut failed = None;
    let join = |base: &str, href: &str| {
        let read = Python::attach(|py| -> PyResult<(String, String)> {
            let to = urljoin.bind(py).call1((base, href))?;
            let scheme = urlsplit.bind(py).call1((&to,))?.getattr("scheme")?;
            Ok((to.extract()?, scheme.extract()?))
        });
        match read {
            Ok(read) => Some(read),
            Err(e) => {
                let unreadable = Python::attach(|py| e.is_instance_of::<PyValueError>(py));
                if !unreadable {
                    failed = Some(e);
                }
                None
            }
        }
    };
    let text = py.detach(|| {
        let mut reader = Marked {
            plain: Readable::default(),
            base,
            open: Vec::new(),
            counts: HashMap::new(),
            work: 0,
            join,
        };
        html::read(page, names, &mut reader);
        reader.ended("a");
        reader.plain.text()
    });
    failed.map_or(Ok(text), Err)
}

// What harness/providers/search/fetch.py calls.
#[pymodule(name = "fetch")]
pub mod part {
    #[pymodule_export]
    use super::{marked, readable};
}
