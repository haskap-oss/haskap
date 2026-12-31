// harness/platform/shared/native/src/checks/quotes.rs
// Purpose: The quotations of a report, the source each one cites, and whether its words are in a source.
// Used by: harness/checks/quotes.py, whose header says what counts as a quotation and what cites a source.

use std::collections::HashMap;

use indexmap::IndexMap;
use pyo3::prelude::*;

use crate::pyre::{
    Halves, Lazy, Re, is_space, is_word, len, lines, lines_and_ends, lower, normal, one_line, strip,
};

macro_rules! patterns {
    ($($name:ident = $pattern:expr, $flags:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| Re::new($pattern, $flags));)*
    };
}

patterns! {
    SPAN = r"`[^`\n]*`", "";
    FRONT = r"\A---[ \t]*\n.*?\n---[ \t]*\n", "s";
    LINK = r#"\[([^\]\n]{0,300})\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)"#, "";
    REF = r"\[\^?(\d{1,4})\]", "";
    URL = r#"https?://[^\s)\]>\"']+"#, "";
    ELLIPSIS = r"\s*(?:\.\s?\.\s?\.|…|\[\s*\.\.\.\s*\])\s*", "";
    ATTRIBUTION = r"^(?:[-—–~]{1,2})\s*\S", "";
    REFERENCE = r"^\s*(?:[-*]\s+)?(?:\[\^?(\d{1,4})\]:?|(\d{1,4})[.)])\s+(.+)\Z", "";
    ALIAS = r"^\s*[-*]\s+([^:\n]{1,200}):\s+(\S.{0,400})\Z", "";
}

// Returns: ``text`` as a quotation is compared with its source: Unicode compatibility forms, curly quotes and
//   apostrophes straight, dashes as "-", a word hyphenated across a line joined, Markdown emphasis marks dropped,
//   lower-cased with white space runs collapsed.
fn comparable(text: &str) -> String {
    let text = normal("NFKC", text);
    let same = |c: char| match c {
        '\u{2018}'..='\u{201b}' | '\u{2032}' => Some('\''),
        '\u{201c}'..='\u{201e}' | '\u{2033}' => Some('"'),
        '\u{2010}'..='\u{2015}' | '\u{2212}' => Some('-'),
        '\u{ad}' | '\u{200b}' => None,
        c => Some(c),
    };
    let text: Vec<char> = text.chars().filter_map(same).collect();
    let mut joined: Vec<char> = Vec::with_capacity(text.len());
    let (mut i, mut free) = (0, 0);
    while let Some(c) = text.get(i) {
        // (A letter that ended one join does not start the next.)
        if *c == '-' && i > free && is_word(text[i - 1]) {
            let gap = text[i + 1..].iter().take_while(|c| is_space(**c)).count();
            let next = i + 1 + gap;
            if text[i + 1..next].contains(&'\n') && text.get(next).is_some_and(|c| is_word(*c)) {
                joined.push(text[next]);
                i = next + 1;
                free = i;
                continue;
            }
        }
        joined.push(*c);
        i += 1;
    }
    drop(text);
    // (A mark that stands alone between white space is no emphasis.)
    let is_mark = |c: &char| matches!(c, '*' | '_');
    let solid = |at: Option<usize>| {
        let c = at.and_then(|at| joined.get(at));
        c.is_some_and(|c| !is_space(*c))
    };
    let kept = joined
        .iter()
        .enumerate()
        .filter(|(i, c)| !is_mark(c) || !(solid(i.checked_sub(1)) || solid(i.checked_add(1))));
    lower(&one_line(&kept.map(|(_, c)| c).collect::<String>()))
}

// Returns: Whether ``quote`` is in ``flat`` (a source's comparable text): each of its parts (split at an
//   ellipsis) in order.
fn found_in(quote: &str, flat: &str) -> bool {
    let parts = ELLIPSIS.split(quote).into_iter().map(comparable);
    let parts: Vec<String> = parts
        .map(|p| p.trim_matches([' ', '"', '\'']).to_string())
        .filter(|p| !p.is_empty())
        .collect();
    let mut rest = flat;
    for part in &parts {
        let Some(at) = rest.find(part.as_str()) else {
            return false;
        };
        rest = &rest[at + part.len()..];
    }
    !parts.is_empty()
}

// Returns: Where each code block of ``text`` is: from a line that starts with ``` or ~~~ (the blank lines before it are
//   its own too) to the next line that is only the same mark, with the blank lines after that. One that is not closed
//   is none.
fn code_blocks(text: &str) -> Vec<(usize, usize)> {
    let past_blanks = |from: usize| text.len() - text[from..].trim_start_matches(is_space).len();
    // Each line that starts with a mark: where it starts (blank lines before it are it too), its mark, and where a
    // block it closes ends (None when more is on it).
    let (mut marks, mut line) = (vec![], Some(0));
    while let Some(start) = line {
        let at = past_blanks(start);
        if let Some(mark) = ["```", "~~~"]
            .iter()
            .position(|mark| text[at..].starts_with(mark))
        {
            let end = past_blanks(at + 3);
            let last_line = text[at + 3..end].rfind('\n').map(|n| at + 3 + n);
            let end = if end == text.len() {
                Some(end)
            } else {
                last_line
            };
            marks.push((start, mark, end));
        }
        line = text[at..].find('\n').map(|n| at + n + 1);
    }
    let (mut out, mut from, mut each) = (vec![], 0, marks.iter().enumerate());
    // (Nothing closes a later block of a mark that did not close an earlier one.)
    let mut unclosed = [false; 2];
    while let Some((i, (start, mark, _))) = each.next() {
        if unclosed[*mark] {
            continue;
        }
        let closes = |m: &&(usize, usize, Option<usize>)| m.1 == *mark && m.2.is_some();
        let Some(n) = marks[i + 1..].iter().position(|m| closes(&m)) else {
            unclosed[*mark] = true;
            continue;
        };
        let end = marks[i + 1 + n].2.unwrap_or_default();
        out.push((from.max(*start), end));
        from = end + usize::from(!text[..end].ends_with('\n'));
        each.nth(n);
    }
    out
}

// Returns: ``report`` with its front matter (a leading "---" block of metadata, as GPT Researcher writes its
//   query), code blocks and code spans blanked (as many characters, so positions hold).
fn without_code(report: &str) -> String {
    let blank = |text: &str| -> String {
        let each = text.chars().map(|c| if c == '\n' { '\n' } else { ' ' });
        each.collect()
    };
    let report = FRONT.put(report, |m| blank(m.text(0)));
    let (mut text, mut from) = (String::with_capacity(report.len()), 0);
    for (start, end) in code_blocks(&report) {
        text.push_str(&report[from..start]);
        text.push_str(&blank(&report[start..end]));
        from = end;
    }
    text.push_str(&report[from..]);
    SPAN.put(&text, |m| blank(m.text(0)))
}

fn is_quote(c: char) -> bool {
    matches!(c, '"' | '“' | '”')
}

// One quotation of a report: its words, where it ends, and (for a block quote) its own attribution line, where
// its citation is looked for first.
struct Quote {
    text: String,
    end: usize,
    attribution: String,
}

fn count(text: &str) -> usize {
    crate::py::words(text).count()
}

// Returns: Where the double-quoted text is that starts at the quotation mark ``at``: its inside of 8 to 2000
//   characters on one line, and its end after the mark that closes it.
fn quoted(text: &str, at: usize) -> Option<(&str, usize)> {
    let start = at + text[at..].chars().next()?.len_utf8();
    let inside = &text[start..];
    let end = inside.find(|c| is_quote(c) || c == '\n')?;
    let close = inside[end..].chars().next().filter(|c| is_quote(*c))?;
    let inside = &inside[..end];
    let sound = (8..=2000).contains(&len(inside));
    sound.then(|| (inside, start + end + close.len_utf8()))
}

// Returns: The quotation a Markdown block quote's lines make (ending at ``end``), its last line taken as its
//   attribution when it starts with a dash ("— Source [1]"); None when it has fewer than ``least`` words.
fn block_quote(lines: &[&str], end: usize, least: usize) -> Option<Quote> {
    let mut lines: Vec<&str> = lines.iter().copied().filter(|l| !l.is_empty()).collect();
    let attribution = lines.pop_if(|last| ATTRIBUTION.is_in(last));
    let words = lines.join(" ");
    let mut words = strip(&words);
    if words.starts_with(is_quote)
        && let Some((inside, _)) = quoted(words, 0).filter(|q| q.1 == words.len())
    {
        words = strip(inside);
    }
    (count(words) >= least).then(|| Quote {
        text: words.into(),
        end,
        attribution: attribution.unwrap_or_default().into(),
    })
}

// Returns: The quotations of a report (the text without code), in order: double-quoted words of at least
//   ``least`` words, and each Markdown block quote; the first ``most``.
fn quotations(text: &str, least: usize, most: usize) -> Vec<Quote> {
    let (mut out, mut from): (Vec<Quote>, usize) = (vec![], 0);
    while let Some(at) = text[from..].find(is_quote).map(|at| from + at) {
        let Some((inside, end)) = quoted(text, at) else {
            from = at + text[at..].chars().next().map_or(1, char::len_utf8);
            continue;
        };
        let words = strip(inside);
        if count(words) >= least {
            out.push(Quote {
                text: words.into(),
                end,
                attribution: String::new(),
            });
        }
        from = end;
    }
    let (mut block, mut at): (Vec<&str>, usize) = (vec![], 0);
    for (_, line) in lines_and_ends(text).into_iter().chain([("", "")]) {
        let said = strip(line);
        if said.starts_with('>') {
            block.push(strip(said.trim_start_matches('>')));
        } else if !block.is_empty() {
            if let Some(quote) = block_quote(&block, at, least)
                && !out.iter().any(|q| q.text == quote.text)
            {
                out.push(quote);
            }
            block.clear();
        }
        at += line.len();
    }
    out.sort_by_key(|q| q.end);
    out.truncate(most);
    out
}

// Returns: The report's list of references ({number: its line}), from lines that start with "[n]", "[^n]:" or
//   "n." (after any list mark).
fn references(text: &str) -> HashMap<&str, &str> {
    let mut out = HashMap::new();
    for m in lines(text).into_iter().filter_map(|l| REFERENCE.search(l)) {
        let number = m.get(1).unwrap_or(m.text(2));
        out.entry(number).or_insert(strip(m.text(3)));
    }
    out
}

// Returns: The file name of ``path`` (Python's Path(path).name).
fn name_of(path: &str) -> &str {
    let split = |c: char| c == '/' || (cfg!(windows) && c == '\\');
    let mut parts = path.split(split).filter(|p| !matches!(*p, "" | "."));
    parts.next_back().unwrap_or_default()
}

// The sources a report may cite: their names (relative paths), each by its file name, and the report's own names
// for them.
struct Sources<'t> {
    names: &'t [String],
    by_file: HashMap<&'t str, &'t str>,
    alias: IndexMap<&'t str, &'t str>,
    // Every name a source may be named by, and the source.
    named: Vec<(&'t str, String)>,
}

impl<'t> Sources<'t> {
    fn of(text: &'t str, names: &'t [String]) -> Self {
        let by_file: HashMap<&str, &str> = names.iter().map(|k| (name_of(k), k.as_str())).collect();
        // (From lines of the form "- key: file": PaperQA lists its documents so.)
        let mut alias = IndexMap::new();
        for m in lines(text).into_iter().filter_map(|l| ALIAS.search(l)) {
            let file = strip(m.text(2));
            if by_file.contains_key(file) || names.iter().any(|n| n == file) {
                alias.insert(strip(m.text(1)), file);
            }
        }
        let mut out = Sources {
            names,
            by_file,
            alias: IndexMap::new(),
            named: vec![],
        };
        let mut named: IndexMap<&str, String> = IndexMap::new();
        for name in names {
            named.insert(name, name.clone());
        }
        for name in names {
            named.insert(name_of(name), name.clone());
        }
        for (key, file) in &alias {
            named.insert(key, out.resolve(file));
        }
        out.alias = alias;
        let sound = |n: &(&str, String)| !n.0.is_empty() && !n.1.is_empty();
        out.named = named.into_iter().filter(sound).collect();
        out
    }

    // Returns: The source a citation names (by relative path or by file name), "web:<url>" for a web page, or ""
    //   when it names none of them.
    fn resolve(&self, target: &str) -> String {
        let target = strip(target).trim_matches(['<', '>']);
        if target.is_empty() {
            return String::new();
        }
        let target = target.strip_prefix("file://").unwrap_or(target);
        if URL.whole(target).is_some() {
            return format!("web:{target}");
        }
        let target = target.split('#').next().unwrap_or_default();
        let alias = self.alias.get(target).copied().unwrap_or_default();
        let plain = target.trim_start_matches(['.', '/']);
        for name in [target, plain, name_of(target), alias] {
            if self.names.iter().any(|n| n == name) {
                return name.into();
            }
            if let Some(source) = self.by_file.get(name) {
                return (*source).into();
            }
        }
        String::new()
    }

    // Returns: The source that ``text`` names first by file name, path or the report's own key for it, and where.
    fn named_in(&self, text: &str) -> Option<(usize, &str)> {
        let each = self.named.iter();
        let found = each.filter_map(|(name, source)| Some((text.find(name)?, source.as_str())));
        // (The first of those at one place.)
        found.reduce(|best, one| if one.0 < best.0 { one } else { best })
    }

    // Returns: The source a quotation cites: the first citation within ``window`` characters after it in its
    //   paragraph, resolved; "web:<url>" for a web page; "?<words>" when it cites something that is none of the
    //   sources; "" when it cites nothing.
    fn cited(
        &self,
        text: &str,
        quote: &Quote,
        refs: &HashMap<&str, &str>,
        window: usize,
    ) -> String {
        let after = &text[quote.end..];
        let end = after
            .char_indices()
            .nth(window)
            .map_or(after.len(), |c| c.0);
        let mut after = after[..end]
            .split("\n\n")
            .next()
            .unwrap_or_default()
            .to_string();
        if !quote.attribution.is_empty() {
            after = format!("{}\n{after}", quote.attribution);
        }
        let mut hits: Vec<(usize, String)> = vec![];
        for m in LINK.all(&after) {
            let mut found = self.resolve(m.text(2));
            if found.is_empty() {
                found = format!("?{}", m.text(2));
            }
            hits.push((m.span().0, found));
        }
        for m in REF.all(&after) {
            let line = refs.get(m.text(1)).copied().unwrap_or_default();
            let url = URL.search(line).map(|u| self.resolve(u.text(0)));
            let mut found = url.unwrap_or_default();
            if found.is_empty() {
                found = self.named_in(line).map_or(String::new(), |n| n.1.into());
            }
            if found.is_empty() {
                let line: String = line.chars().take(200).collect();
                found = format!("?[{}] {line}", m.text(1));
                found.truncate(found.trim_end_matches(is_space).len());
            }
            hits.push((m.span().0, found));
        }
        if let Some((at, source)) = self.named_in(&after) {
            hits.push((at, source.into()));
        }
        let first = hits.into_iter().min_by_key(|h| h.0);
        first.map(|h| h.1).unwrap_or_default()
    }
}

// The text of a source as quotations are compared with it.
#[pyclass(frozen)]
struct Flat {
    halves: Halves,
    text: String,
}

#[pymethods]
impl Flat {
    #[new]
    fn new(py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<Flat> {
        let (halves, [text]) = Halves::of([text])?;
        let text = py.detach(|| comparable(&text));
        Ok(Flat { halves, text })
    }

    // Returns: Whether the quotation ``quote`` is in it: each of its parts (split at an ellipsis) in order.
    fn has(&self, py: Python<'_>, quote: &Bound<'_, PyAny>) -> PyResult<bool> {
        let (_, quote) = self.halves.take(quote)?;
        Ok(py.detach(|| found_in(&quote, &self.text)))
    }
}

// What harness/checks/quotes.py calls.
#[pymodule(name = "quotes")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Flat;

    type Cited<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>);

    #[pyfunction]
    fn comparable<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([text])?;
        let made = text.py().detach(|| super::comparable(&read));
        halves.back(text.py(), &made)
    }

    #[pyfunction]
    fn found_in(quote: &Bound<'_, PyAny>, flat: &Bound<'_, PyAny>) -> PyResult<bool> {
        let (_, [quote, flat]) = Halves::of([quote, flat])?;
        Ok(super::found_in(&quote, &flat))
    }

    // Returns: Each quotation of ``report`` and the source it cites (Sources::cited), the sources being ``names``.
    #[pyfunction]
    fn cited<'py>(
        report: Bound<'py, PyAny>,
        names: Vec<Bound<'py, PyAny>>,
        least: usize,
        most: usize,
        window: usize,
    ) -> PyResult<Vec<Cited<'py>>> {
        let py = report.py();
        let mut texts = names;
        texts.push(report);
        let (halves, mut names) = Halves::many(&texts)?;
        let report = names.pop().unwrap_or_default();
        let found = py.detach(|| {
            let text = without_code(&report);
            let (refs, sources) = (references(&text), Sources::of(&text, &names));
            let quotes = quotations(&text, least, most).into_iter();
            let each = quotes.map(|q| {
                let source = sources.cited(&text, &q, &refs, window);
                (q.text, source)
            });
            each.collect::<Vec<_>>()
        });
        let each = found.into_iter();
        each.map(|(text, source)| Ok((halves.back(py, &text)?, halves.back(py, &source)?)))
            .collect()
    }
}
