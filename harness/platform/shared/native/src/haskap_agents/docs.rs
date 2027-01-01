// harness/platform/shared/native/src/haskap_agents/docs.rs
// Purpose: Haskap's documentation as the Help assistant searches and reads it: its sections (a heading and what follows it
//   up to the next), found by keyword weights (BM25), and one of them, or a whole file, as text.
// Used by: harness/haskap_agents/helper.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;
use regex::Regex;

use crate::chars;
use crate::data::{Any, Dict, dict, text};
use crate::files;
use crate::py::{Text, joined};
use crate::walk;

// How much of a section a search shows (characters).
const EXCERPT_CHARS: usize = 280;
// Words that say nothing about what is looked for.
const STOP: &[&str] = &[
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "does", "for", "from",
    "how", "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "so", "that", "the", "this",
    "to", "was", "what", "when", "where", "which", "who", "why", "will", "with", "you", "your",
    "haskap", "s", "t",
];

// One documentation file, as the disk says it is.
#[derive(Clone, PartialEq)]
struct Page {
    path: PathBuf,
    // ("docs/..." with forward slashes.)
    rel: Text,
    changed: Option<SystemTime>,
    size: u64,
}

// A section as its file has it.
struct Piece {
    anchor: Text,
    title: Text,
    // The file's first heading.
    page_title: Text,
    // The heading and its body up to the next heading.
    text: Text,
}

// A section as it is searched. (Its text is read from its file again when it is shown.)
struct Section {
    page: usize,
    // Which of its file's sections it is.
    nth: usize,
    anchor: Text,
    title_words: Vec<Vec<u8>>,
    page_words: Arc<Vec<Vec<u8>>>,
    // All of its words as written, in lower case, a space between two.
    words: Box<[u8]>,
    // How many words it is searched by (at least 1).
    length: usize,
}

struct Index {
    root: PathBuf,
    pages: Vec<Page>,
    sections: Vec<Section>,
    // Each word: the sections it is in, with how often.
    found: HashMap<Vec<u8>, Vec<(usize, u32)>>,
    // The mean length in words.
    average: f64,
}

static INDEX: Mutex<Option<Arc<Index>>> = Mutex::new(None);

// ---- words

fn is_stop(word: &[u8]) -> bool {
    STOP.iter().any(|x| x.as_bytes() == word)
}

// Returns: ``word`` reduced to a crude stem ("devices" and "device" match).
fn stem(word: &[u8]) -> Vec<u8> {
    let n = word.len();
    if n > 4 && word.ends_with(b"ies") {
        return [&word[..n - 3], b"y"].concat();
    }
    let gone = if n > 5 && word.ends_with(b"ing") {
        3
    } else if n > 4 && word.ends_with(b"ed") {
        2
    } else {
        usize::from(n > 3 && word.ends_with(b"s") && !word.ends_with(b"ss"))
    };
    word[..n - gone].to_vec()
}

// Yields: The runs of a to z and 0 to 9 in ``lowered``.
fn plain_words(lowered: &[u8]) -> impl Iterator<Item = &[u8]> {
    lowered
        .split(|b| !(b.is_ascii_lowercase() || b.is_ascii_digit()))
        .filter(|w| !w.is_empty())
}

// Returns: plain_words, a space between two.
fn all_words(lowered: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(lowered.len());
    for word in plain_words(lowered) {
        if !out.is_empty() {
            out.push(b' ');
        }
        out.extend_from_slice(word);
    }
    out
}

// Yields: The words of ``lowered`` it is searched by: stemmed, common ones left out.
fn words_of(lowered: &[u8]) -> impl Iterator<Item = Vec<u8>> {
    plain_words(lowered).filter(|w| !is_stop(w)).map(stem)
}

// ---- sections

// Returns: The title of line ``line`` when it is a heading (one to six "#", a space, the title; "#"s at its end are no part of it).
fn heading(line: &[u8]) -> Option<&[u8]> {
    let marks = line.iter().take_while(|b| **b == b'#').count();
    let after = &line[marks..];
    if !(1..=6).contains(&marks) || after.is_empty() || !chars::is_space(chars::first(after).0) {
        return None;
    }
    let title = chars::lstrip(after, chars::is_space);
    if title.is_empty() {
        // (Spaces alone: the last is the title, when another stands before it.)
        return (chars::len(after) > 1).then(|| chars::end(after, 1));
    }
    let end = chars::rstrip(title, chars::is_space);
    let end = chars::rstrip(end, chars::one_of("#"));
    let end = chars::rstrip(end, chars::is_space).len();
    Some(&title[..end.max(chars::at(title, 1))])
}

// Returns: A heading as plain words: links as their text, code and emphasis marks left out.
fn plain_title(raw: &[u8]) -> Text {
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"!?\[([^\]]*)\]\([^)]*\)").expect("a right expression"));
    let raw = String::from_utf8_lossy(raw);
    let mut said = LINK.replace_all(&raw, "$1").into_owned();
    said.retain(|c| !matches!(c, '`' | '*'));
    Text::part(chars::strip(said.as_bytes()))
}

// Returns: The anchor GitHub gives heading ``title`` (lower case, punctuation left out, spaces as hyphens), before those
//   that are there already are numbered.
fn slug(title: &Text) -> Vec<u8> {
    let mut out = Vec::new();
    for (_, c) in chars::each(&chars::lowered(title.as_ref())) {
        if c == u32::from(b' ') {
            out.push(b'-');
        } else if chars::is_word(c) || c == u32::from(b'-') {
            chars::push(&mut out, c);
        }
    }
    out
}

// Returns: The sections of file ``page``, none for one that cannot be read. Headings inside code blocks are none.
fn pieces(page: &Page) -> Vec<Piece> {
    let text = std::fs::read(&page.path).ok();
    let Some(text) = text.and_then(|x| String::from_utf8(x).ok()) else {
        return Vec::new();
    };
    let name = page.rel.as_ref().rsplit(|b| *b == b'/').next();
    let name = name.unwrap_or_default();
    let stem = name.strip_suffix(b".md").filter(|x| !x.is_empty());
    let mut out = Vec::new();
    let mut used: HashMap<Vec<u8>, usize> = HashMap::new();
    let mut page_title = Text::default();
    let (mut anchor, mut title) = (Text::default(), Text::part(stem.unwrap_or(name)));
    let mut body: Vec<&[u8]> = Vec::new();
    let mut fence = false;
    let mut push = |anchor: &Text, title: &Text, page_title: &Text, body: &[&[u8]]| {
        let body = body.join(&b'\n');
        let body = chars::strip(&body);
        if !body.is_empty() {
            let page_title = if page_title.is_empty() {
                title
            } else {
                page_title
            };
            out.push(Piece {
                anchor: anchor.clone(),
                title: title.clone(),
                page_title: page_title.clone(),
                text: Text::part(body),
            });
        }
    };
    for line in chars::lines(text.as_bytes()) {
        let start = chars::lstrip(line, chars::is_space);
        if start.starts_with(b"```") || start.starts_with(b"~~~") {
            fence = !fence;
        }
        let Some(raw) = (if fence { None } else { heading(line) }) else {
            body.push(line);
            continue;
        };
        push(&anchor, &title, &page_title, &body);
        title = plain_title(raw);
        let base = slug(&title);
        let times = used.entry(base.clone()).or_default();
        anchor = Text::part(&base);
        if *times > 0 {
            anchor.push(format!("-{times}"));
        }
        *times += 1;
        if page_title.is_empty() {
            page_title = title.clone();
        }
        body = vec![line];
    }
    push(&anchor, &title, &page_title, &body);
    out
}

// ---- the index

// Returns: Every Markdown file below ``root``, in the order of their paths, none of the folders ``left_out`` of its top.
fn pages(root: &Path, left_out: &[String]) -> Vec<Page> {
    let mut found = Vec::new();
    let mut folders = vec![(root.to_owned(), Vec::<Text>::new())];
    while let Some((folder, parts)) = folders.pop() {
        for entry in std::fs::read_dir(&folder).into_iter().flatten().flatten() {
            let name = walk::text(&entry.file_name());
            if parts.is_empty() && left_out.iter().any(|x| name.is(x)) {
                continue;
            }
            let parts: Vec<Text> = parts.iter().cloned().chain([name]).collect();
            if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                folders.push((entry.path(), parts));
                continue;
            }
            // (A link to a file is that file.)
            let is_page = parts.last().is_some_and(|name| name.ends_with(".md"));
            let about = is_page
                .then(|| std::fs::metadata(entry.path()).ok())
                .flatten();
            if let Some(about) = about.filter(std::fs::Metadata::is_file) {
                let mut rel = Text::from("docs");
                for part in &parts {
                    rel.push("/");
                    rel.push(part);
                }
                let page = Page {
                    path: entry.path(),
                    rel,
                    changed: about.modified().ok(),
                    size: about.len(),
                };
                found.push((parts, page));
            }
        }
    }
    found.sort_by(|a, b| a.0.cmp(&b.0));
    found.into_iter().map(|(_, page)| page).collect()
}

// Returns: The documentation below ``root`` as it is searched, read again when a file of it changed.
fn index(root: &Path, left_out: &[String]) -> Arc<Index> {
    let pages = pages(root, left_out);
    let mut held = INDEX.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(index) = &*held
        && index.root == root
        && index.pages == pages
    {
        return index.clone();
    }
    let mut sections: Vec<Section> = Vec::new();
    let mut found: HashMap<Vec<u8>, Vec<(usize, u32)>> = HashMap::new();
    for (at, page) in pages.iter().enumerate() {
        let mut of_page = (Text::default(), Arc::default());
        for (nth, piece) in pieces(page).into_iter().enumerate() {
            let n = sections.len();
            let lowered = chars::lowered(piece.text.as_ref());
            let mut length = 0;
            for word in words_of(&lowered) {
                length += 1;
                let within = found.entry(word).or_default();
                match within.last_mut() {
                    Some((at, times)) if *at == n => *times += 1,
                    _ => within.push((n, 1)),
                }
            }
            let title_words = |title: &Text| words_of(&chars::lowered(title.as_ref())).collect();
            if nth == 0 || of_page.0 != piece.page_title {
                let words = Arc::new(title_words(&piece.page_title));
                of_page = (piece.page_title, words);
            }
            sections.push(Section {
                page: at,
                nth,
                title_words: title_words(&piece.title),
                page_words: of_page.1.clone(),
                anchor: piece.anchor,
                words: all_words(&lowered).into(),
                length: length.max(1),
            });
        }
    }
    found.values_mut().for_each(Vec::shrink_to_fit);
    let all: usize = sections.iter().map(|s| s.length).sum();
    let index = Arc::new(Index {
        root: root.to_owned(),
        pages,
        average: all as f64 / sections.len().max(1) as f64,
        sections,
        found,
    });
    *held = Some(index.clone());
    index
}

impl Index {
    // Returns: The ``most`` sections that fit ``query`` best, each with the part of it that shows why; those of the files ``hidden``, and
    //   those about what they are, not (none is hidden when it is empty).
    // (Keyword weights, BM25 over a section's words; its heading and its page's title count more, and so do the query's word pairs found
    // as written.)
    fn search(&self, query: &[u8], most: usize, hidden: &[String]) -> Vec<(&Page, Piece, Text)> {
        let lowered = chars::lowered(query);
        let mut terms: Vec<(Vec<u8>, f64)> = Vec::new();
        for word in words_of(&lowered) {
            if terms.iter().all(|(w, _)| *w != word) {
                let held = self.found.get(&word).map_or(0, Vec::len) as f64;
                let all = self.sections.len() as f64;
                let weight = (1.0 + (all - held + 0.5) / (held + 0.5)).ln();
                terms.push((word, weight));
            }
        }
        let raw: Vec<&[u8]> = plain_words(&lowered).collect();
        let pairs: Vec<Vec<u8>> = raw
            .windows(2)
            .filter(|w| !(is_stop(w[0]) && is_stop(w[1])))
            .map(|w| w.join(&b' '))
            .collect();
        let mut scored = Vec::new();
        for (n, s) in self.sections.iter().enumerate() {
            if self.is_hidden(s, hidden) {
                continue;
            }
            let mut score = 0.0;
            for (word, weight) in &terms {
                let within = self.found.get(word).map_or(&[][..], Vec::as_slice);
                if let Ok(i) = within.binary_search_by_key(&n, |x| x.0) {
                    let times = f64::from(within[i].1);
                    let long = 0.25 + 0.75 * s.length as f64 / self.average;
                    score += weight * times * 2.2 / (times + 1.2 * long);
                }
                if s.title_words.contains(word) {
                    score += 2.0 * weight;
                }
                if s.page_words.contains(word) {
                    score += 0.5 * weight;
                }
            }
            if score <= 0.0 {
                continue;
            }
            let as_written = pairs.iter().filter(|pair| chars::has(&s.words, pair));
            score += as_written.map(|_| 1.5).sum::<f64>();
            scored.push((score, s));
        }
        scored.sort_by(|a, b| b.0.total_cmp(&a.0));
        terms.sort_by(|a, b| b.1.total_cmp(&a.1));
        let shown = scored.into_iter().take(most).filter_map(|(_, s)| {
            let page = &self.pages[s.page];
            let piece = pieces(page).into_iter().nth(s.nth)?;
            let excerpt = excerpt(&piece.text, &terms);
            Some((page, piece, excerpt))
        });
        shown.collect()
    }

    fn is_hidden(&self, s: &Section, hidden: &[String]) -> bool {
        let rel = &self.pages[s.page].rel;
        hidden.iter().any(|x| rel.is(x)) || !hidden.is_empty() && s.anchor.is("experiments")
    }
}

// Returns: About EXCERPT_CHARS of a section's ``text`` around the first place one of ``terms`` (the first that is there) is found, on one line.
fn excerpt(text: &Text, terms: &[(Vec<u8>, f64)]) -> Text {
    let mut bare = text.as_ref().to_vec();
    bare.retain(|b| !b"`*#>|".contains(b));
    let said = chars::flat(&bare);
    let lowered = chars::lowered(&said);
    let at = terms
        .iter()
        .find_map(|(word, _)| chars::find(&lowered, word));
    let at = at.map_or(0, |i| chars::len(&lowered[..i]));
    let start = at.saturating_sub(EXCERPT_CHARS / 3);
    let left = &said[chars::at(&said, start)..];
    let piece = chars::cut(left, EXCERPT_CHARS);
    joined(&[
        &if start > 0 { "…" } else { "" },
        &chars::strip(piece),
        &if piece.len() < left.len() { "…" } else { "" },
    ])
}

fn refused(why: Text) -> PyErr {
    PyValueError::new_err((why,))
}

// What harness/haskap_agents/helper.py calls.
#[pymodule(name = "help_docs")]
pub mod part {
    use super::*;

    // Returns: The best ``most`` sections of the documentation below ``root`` for ``query``: [{"path", "anchor", "title", "excerpt"}];
    //   [] when nothing matches. ``left_out``: the folders of it that are not help; ``hidden``: the files of it that are not to be told of
    //   now, nor any section "experiments" then.
    #[pyfunction]
    fn search<'py>(
        py: Python<'py>,
        root: PathBuf,
        left_out: Vec<String>,
        query: &Any<'py>,
        most: usize,
        hidden: Vec<String>,
    ) -> PyResult<Bound<'py, PyList>> {
        let query = text(query)?;
        let index = py.detach(|| index(&root, &left_out));
        let found = py.detach(|| index.search(query.as_ref(), most, &hidden));
        let out = PyList::empty(py);
        for (page, piece, excerpt) in found {
            out.append(dict!(py, {
                "path" => &page.rel,
                "anchor" => piece.anchor,
                "title" => piece.title,
                "excerpt" => excerpt,
            }))?;
        }
        Ok(out)
    }

    // Returns: One section of the documentation: {"path", "anchor", "title", "href", "text" (at most ``most`` characters), "cut"
    //   (whether it was longer)}; with no anchor, the file from its top. ``left_out``, ``hidden``: as for search.
    // Errors: ValueError, in plain words, for a path outside it (an absolute path, "..", a backslash, a file that is not Markdown, one in a
    //   folder ``left_out``), a file that is not there or is ``hidden``, or an anchor the file does not have.
    #[pyfunction]
    fn read<'py>(
        root: PathBuf,
        left_out: Vec<String>,
        path: &Any<'py>,
        anchor: &Any<'py>,
        most: usize,
        hidden: Vec<String>,
    ) -> PyResult<Dict<'py>> {
        let py = path.py();
        let mut asked = text(path)?.trimmed();
        let hash = chars::one_of("#");
        let mut anchor = Text::part(chars::lstrip(text(anchor)?.trimmed().as_ref(), &hash));
        if let Some((before, after)) = asked.cut_at(b'#') {
            asked = before;
            if anchor.is_empty() {
                anchor = after;
            }
        }
        let name = asked.as_ref();
        if name.is_empty()
            || name.starts_with(b"/")
            || name.contains(&b'\\')
            || name.contains(&0)
            || chars::split(name, b'/').any(|part| part == b"..")
        {
            return Err(refused(
                "Give a documentation file under docs/, such as docs/install/remote.md: nothing outside it can be \
                 read."
                    .into(),
            ));
        }
        let name = name.strip_prefix(b"./").unwrap_or(name);
        let name = Text::part(name.strip_prefix(b"docs/").unwrap_or(name));
        let top = Text::part(chars::split(name.as_ref(), b'/').next().unwrap_or_default());
        if !name.ends_with(".md") || left_out.iter().any(|x| top.is(x)) {
            return Err(refused(
                "Only Haskap's English documentation (docs/**/*.md) can be read.".into(),
            ));
        }
        let real = files::resolve(py, &root)?;
        let full = files::resolve(py, &files::within(py, &real, &name)?)?;
        let inside = full.strip_prefix(&real).ok().filter(|_| full.is_file());
        let Some(inside) = inside else {
            return Err(refused(joined(&[
                &"There is no documentation file docs/",
                &name,
                &"; search with search_docs.",
            ])));
        };
        let mut rel = Text::from("docs");
        for part in inside {
            rel.push("/");
            rel.push(walk::text(part));
        }
        if !hidden.is_empty() && (hidden.iter().any(|x| rel.is(x)) || anchor.is("experiments")) {
            return Err(refused(joined(&[
                &"docs/",
                &name,
                &" is about an Experiment (Crews, voice calls or custom entries), which is off here; it is not in the \
                  help now. Search with search_docs.",
            ])));
        }
        let pages = py.detach(|| pages(&root, &left_out));
        let rows: Vec<Piece> = pages
            .iter()
            .filter(|p| p.rel == rel)
            .flat_map(pieces)
            .collect();
        let (said, title) = if anchor.is_empty() {
            let all: Vec<&[u8]> = rows.iter().map(|s| s.text.as_ref()).collect();
            let stem = || full.file_stem().map(walk::text).unwrap_or_default();
            let title = rows.first().map_or_else(stem, |s| s.page_title.clone());
            (Text::part(&all.join(&b"\n\n"[..])), title)
        } else if let Some(s) = rows.iter().find(|s| s.anchor == anchor) {
            (s.text.clone(), s.title.clone())
        } else {
            let mut all = Text::default();
            for s in rows.iter().filter(|s| !s.anchor.is_empty()) {
                all.push(if all.is_empty() { "#" } else { ", #" });
                all.push(&s.anchor);
            }
            return Err(refused(joined(&[
                &rel,
                &" has no section #",
                &anchor,
                &"; its sections: ",
                &chars::cut(all.as_ref(), 1500),
            ])));
        };
        let href = if anchor.is_empty() {
            rel.clone()
        } else {
            joined(&[&rel, &"#", &anchor])
        };
        let shown = chars::cut(said.as_ref(), most);
        Ok(dict!(py, {
            "path" => rel,
            "anchor" => anchor,
            "title" => title,
            "href" => href,
            "text" => Text::part(shown),
            "cut" => shown.len() < said.as_ref().len(),
        }))
    }
}
