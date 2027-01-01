// harness/platform/shared/native/src/providers/key_answers.rs
// Purpose: What a web search on a person's API key found, read from the vendor's answer: the results (from its
//   structured search results, sources or annotations only), how many searches it ran, and why the search failed.
//   The answer is not to be trusted: it is only read for titles, addresses and excerpts.
// Used by: lib.rs (harness/providers/search/key_search.py).

use std::collections::HashMap;

use indexmap::IndexMap;
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;

use crate::chars;
use crate::py::Text;
use crate::url;
use crate::val::{Dict, Val, get, text_of, word};

// A result as the record keeps it (harness/providers/search/search.py, Hit), without its address: title, excerpt, date,
// the site's name.
#[derive(Clone, Default)]
struct About {
    title: Text,
    excerpt: Text,
    date: Text,
    site: Text,
}

// The results in order, each address once: the first that has it, with what a later one adds.
#[derive(Default)]
struct Hits(IndexMap<Text, About>);

// Returns: ``value`` as one line of at most ``most`` characters, "" for None.
fn line(value: Option<&Val>, most: usize) -> PyResult<Text> {
    match value {
        None | Some(Val::None) => Ok(Text::default()),
        Some(value) => Ok(cut(&text_of(value)?.squeezed(), most)),
    }
}

fn cut(text: &Text, most: usize) -> Text {
    Text::part(chars::cut(text.as_ref(), most))
}

// Returns: The http(s) address ``value`` is; None for anything else.
fn address(value: Option<&Val>) -> PyResult<Option<Text>> {
    let text = word(value)?.trimmed();
    let start = chars::lowered(chars::cut(text.as_ref(), 8));
    let is_web = start.starts_with(b"http://") || start == b"https://";
    Ok(is_web.then(|| cut(&text, 2000)))
}

// Returns: The name of the site at ``url``, "" for an address that cannot be read.
fn site_of(url: &Text) -> Text {
    let host = url::split(&url.seen())
        .map(|parts| parts.host())
        .unwrap_or_default();
    host.strip_prefix("www.").unwrap_or(&host).into()
}

impl Hits {
    // Adds the result at ``url`` where that is an address; ``[title, excerpt, date, site]`` as the answer has them.
    fn add(
        &mut self,
        url: Option<&Val>,
        [title, excerpt, date, site]: [Option<&Val>; 4],
    ) -> PyResult<()> {
        let Some(url) = address(url)? else {
            return Ok(());
        };
        let site = match site.filter(|s| s.truthy()) {
            Some(site) => line(Some(site), 120)?,
            None => cut(&site_of(&url), 120),
        };
        let about = About {
            title: line(title, 300)?,
            excerpt: line(excerpt, 1000)?,
            date: line(date, 40)?,
            site,
        };
        self.put(url, about);
        Ok(())
    }

    fn put(&mut self, url: Text, new: About) {
        let Some(had) = self.0.get_mut(&url) else {
            self.0.insert(url, new);
            return;
        };
        let pairs = [
            (&mut had.title, new.title),
            (&mut had.excerpt, new.excerpt),
            (&mut had.date, new.date),
            (&mut had.site, new.site),
        ];
        for (had, new) in pairs {
            if had.is_empty() {
                *had = new;
            }
        }
    }
}

// What an answer says it searched.
#[derive(Default)]
struct Found {
    hits: Hits,
    searches: i64,
    failed: Text,
    cut_off: bool,
}

// Returns: The list ``doc`` has under ``key``. Errors: TypeError for an answer without it: it is not that vendor's.
fn rows<'a>(doc: &'a Dict, key: &str) -> PyResult<&'a [Val]> {
    let list = get(doc, key).and_then(Val::list);
    list.ok_or_else(|| PyTypeError::new_err(format!("{key} is not a list")))
}

// Returns: The objects in the list ``of`` has under ``key``, none for anything else.
fn objects<'a>(of: Option<&'a Val>, key: &str) -> impl Iterator<Item = &'a Val> {
    let list = of
        .and_then(|v| v.get(key))
        .and_then(Val::list)
        .unwrap_or_default();
    list.iter().filter(|v| v.dict().is_some())
}

fn is(of: &Val, key: &str, text: &str) -> bool {
    of.get(key).is_some_and(|v| v.is(text))
}

// Returns: The search of a search API: a list of results under ``list``, each with its title, excerpt, date and site
//   under ``keys`` and its address under ``at``.
fn listed(doc: &Dict, list: &str, at: &str, keys: [&str; 4]) -> PyResult<Found> {
    let mut hits = Hits::default();
    for row in rows(doc, list)? {
        hits.add(row.get(at), keys.map(|key| row.get(key)))?;
    }
    Ok(Found {
        hits,
        searches: 1,
        ..Found::default()
    })
}

// Anthropic's: the web_search_tool_result blocks' results, each with what a citation of it quotes (the source's own
// words).
fn anthropic(doc: &Dict) -> PyResult<Found> {
    let (mut out, mut ran) = (Found::default(), 0);
    let mut quoted: HashMap<Text, Text> = HashMap::new();
    for block in rows(doc, "content")? {
        if is(block, "type", "web_search_tool_result") {
            if let Some(failed) = block.get("content").filter(|c| c.dict().is_some()) {
                if out.failed.is_empty() {
                    let code = failed.get("error_code").filter(|c| c.truthy());
                    out.failed = code.map_or_else(|| Ok("error".into()), text_of)?;
                }
                continue;
            }
            ran += 1;
            for row in objects(Some(block), "content") {
                if is(row, "type", "web_search_result") {
                    let about = [row.get("title"), None, row.get("page_age"), None];
                    out.hits.add(row.get("url"), about)?;
                }
            }
        } else if is(block, "type", "text") {
            for cited in objects(Some(block), "citations") {
                let url = word(cited.get("url"))?.trimmed();
                if is(cited, "type", "web_search_result_location") && !quoted.contains_key(&url) {
                    quoted.insert(url, line(cited.get("cited_text"), 1000)?);
                }
            }
        }
    }
    for (url, about) in &mut out.hits.0 {
        about.excerpt = quoted.remove(url).unwrap_or_default();
    }
    let usage = get(doc, "usage").and_then(|u| u.get("server_tool_use"));
    let counted = match usage.and_then(|u| u.get("web_search_requests")) {
        Some(Val::Int(n)) => Some(*n),
        _ => None,
    };
    if ran > 0 {
        // (``max_uses_exceeded`` after a search that ran: the model asked again and got no more.)
        out.failed = Text::default();
    }
    out.searches = counted.unwrap_or(ran);
    out.cut_off = get(doc, "stop_reason").is_some_and(|s| s.is("pause_turn") || s.is("max_tokens"));
    Ok(out)
}

// OpenAI's: the web_search_call items' sources, which only link, titled by the url_citation annotations. (A cited link
// carries OpenAI's own utm_source, so it is matched without its query.)
fn openai(doc: &Dict) -> PyResult<Found> {
    let (mut out, mut sources, mut cited) = (Found::default(), Hits::default(), Hits::default());
    let mut failed = false;
    for item in rows(doc, "output")? {
        if is(item, "type", "web_search_call") {
            let action = item.get("action");
            let kind = action.and_then(|a| a.get("type"));
            if kind.is_some_and(|k| *k != Val::None && !k.is("search")) {
                continue;
            }
            if is(item, "status", "failed") {
                failed = true;
                continue;
            }
            out.searches += 1;
            for source in objects(action, "sources") {
                sources.add(source.get("url"), [None; 4])?;
            }
        } else if is(item, "type", "message") {
            for part in objects(Some(item), "content") {
                for note in objects(Some(part), "annotations") {
                    if is(note, "type", "url_citation") {
                        let about = [note.get("title"), None, None, None];
                        cited.add(note.get("url"), about)?;
                    }
                }
            }
        }
    }
    if out.searches == 0 {
        if failed {
            out.failed = "the search failed".into();
        }
    } else {
        let page = |url: &Text| url.before("?");
        let mut titles: IndexMap<Text, &Text> = IndexMap::new();
        for (url, about) in &cited.0 {
            titles.entry(page(url)).or_insert(&about.title);
        }
        for (url, about) in &mut sources.0 {
            about.title = titles
                .get(&page(url))
                .map_or_else(Text::default, |t| (*t).clone());
        }
        let here: Vec<Text> = sources.0.keys().map(page).collect();
        let here: std::collections::HashSet<Text> = here.into_iter().collect();
        out.hits = sources;
        for (url, about) in cited.0 {
            if !here.contains(&page(&url)) {
                out.hits.put(url, about);
            }
        }
    }
    out.cut_off = get(doc, "status").is_some_and(|s| s.is("incomplete"));
    Ok(out)
}

// OpenRouter's: the url_citation annotations, each a result with the excerpt the search returned; ``counted``: the searches
// it says it ran, where it does.
fn openrouter(doc: &Dict, counted: Option<i64>) -> PyResult<Found> {
    let mut out = Found::default();
    for choice in rows(doc, "choices")? {
        out.cut_off |= is(choice, "finish_reason", "length");
        for note in objects(choice.get("message"), "annotations") {
            if is(note, "type", "url_citation") {
                let of = note
                    .get("url_citation")
                    .filter(|c| c.dict().is_some())
                    .unwrap_or(note);
                let about = [of.get("title"), of.get("content"), None, None];
                out.hits.add(of.get("url"), about)?;
            }
        }
    }
    out.searches = counted.unwrap_or(i64::from(!out.hits.0.is_empty()));
    if out.searches == 0 {
        out.hits = Hits::default();
    }
    Ok(out)
}

#[pymodule(name = "key_answers")]
pub mod part {
    use super::*;

    type Hit = (Text, Text, Text, Text, Text);

    // Returns: (the results, each (title, address, excerpt, date, site), how many searches ran, why it failed, whether the
    //   answer was cut off) of answer ``doc`` of connection ``conn``; ``counted``: the searches an OpenRouter answer
    //   reports. Errors: TypeError for a document that is not that vendor's answer.
    #[pyfunction]
    fn read(conn: &str, doc: Val, counted: Option<i64>) -> PyResult<(Vec<Hit>, i64, Text, bool)> {
        let Val::Dict(doc) = doc else {
            return Err(PyTypeError::new_err("the answer is not a JSON object"));
        };
        let kimi = ["title", "snippet", "date", "site_name"];
        let glm = ["title", "content", "publish_date", "media"];
        let found = match conn {
            "kimi" => listed(&doc, "search_results", "url", kimi)?,
            "glm" => listed(&doc, "search_result", "link", glm)?,
            "anthropic" => anthropic(&doc)?,
            "openai" => openai(&doc)?,
            "openrouter" => openrouter(&doc, counted)?,
            _ => return Err(PyTypeError::new_err("no search of this connection is read")),
        };
        let hit = |(url, a): (Text, About)| (a.title, url, a.excerpt, a.date, a.site);
        let hits = found.hits.0.into_iter().map(hit).collect();
        Ok((hits, found.searches, found.failed, found.cut_off))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_address_of_the_web_is_a_result() {
        for (text, is_one) in [
            ("https://a.example/x", true),
            (" HTTP://a.example", true),
            ("https:/a", false),
            ("javascript:alert(1)", false),
            ("", false),
        ] {
            let found = address(Some(&Val::str(text))).unwrap();
            assert_eq!(found.is_some(), is_one, "{text}");
        }
        assert!(site_of(&"https://www.a.example:80/x".into()).is("a.example"));
    }
}
