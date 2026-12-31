// harness/platform/shared/native/src/haskap_agents/handles.rs
// Purpose: What each agent is called with an @, and who a text calls: the @ name a name has of its own, who has
//   which, and the @ names read out of a message, in any language, as Python counts letters and characters.
// Used by: harness/haskap_agents/handles.py; floor.rs, group_round.rs.

use std::collections::HashSet;
use std::hash::{Hash, Hasher};

use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::chars;
use crate::data::{Any, Dict, call, is, items_at, some, string, text_at};
use crate::py::{Text, joined};

// "@all" asks everyone, "@haskap" is Haskap and "@you" the person: no agent's.
const RESERVED: [&str; 3] = ["all", "haskap", "you"];
// The longest @ name (as an agent's name may be: harness.catalog.custom.LENGTHS).
const MAX: usize = 60;
// What an agent whose name has no letter or digit is called.
const NAMELESS: &str = "agent";

// One agent as @ names see it: its id, name and @ name, whether it is the person's own, and the forms it answers
// to (told by the others).
#[pyclass(frozen, module = "harness.haskap_agents.handles")]
pub struct Named {
    #[pyo3(get)]
    pub id: Text,
    #[pyo3(get)]
    pub name: Text,
    #[pyo3(get)]
    pub handle: Text,
    #[pyo3(get)]
    pub own: bool,
    forms: Vec<Text>,
}

impl Named {
    fn same(&self, o: &Named) -> bool {
        (&self.id, &self.name, &self.handle, self.own) == (&o.id, &o.name, &o.handle, o.own)
    }
}

#[pymethods]
impl Named {
    #[new]
    #[pyo3(signature = (id, name, handle, own = false))]
    fn new(id: Text, name: Text, handle: Text, own: bool) -> Self {
        let forms = forms_of(&id, &name, &handle);
        Named {
            id,
            name,
            handle,
            own,
            forms,
        }
    }

    fn __eq__(&self, other: &Bound<'_, PyAny>) -> bool {
        other.cast::<Named>().is_ok_and(|o| self.same(o.get()))
    }

    fn __hash__(&self) -> u64 {
        let mut into = std::hash::DefaultHasher::new();
        (&self.id, &self.name, &self.handle, self.own).hash(&mut into);
        into.finish()
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<Text> {
        let said = |t: &Text| t.into_pyobject(py)?.repr()?.extract::<Text>();
        Ok(joined(&[
            &"Named(id=",
            &said(&self.id)?,
            &", name=",
            &said(&self.name)?,
            &", handle=",
            &said(&self.handle)?,
            &", own=",
            &if self.own { "True)" } else { "False)" },
        ]))
    }
}

pub type Agent<'py> = Bound<'py, Named>;

// Returns: Whether ``c`` stands in an @ name: a letter or digit of any script, a mark, "_" or, with ``dash``, "-".
fn in_name(c: u32, dash: bool) -> bool {
    chars::is_word(c) || (0x300..0x1EF00).contains(&c) && chars::is_mark(c) || dash && c == 0x2d
}

// Returns: ``text`` in lower case with every character where it was (one whose lower case is longer stays as it
//   is), so places in it are places in ``text``.
fn low(text: &[u8]) -> Vec<u8> {
    let whole = chars::lowered(text);
    if text.is_ascii() || chars::len(&whole) == chars::len(text) {
        return whole;
    }
    let mut out = Vec::with_capacity(text.len());
    for (_, c) in chars::each(text) {
        let mut small = char::from_u32(c).into_iter().flat_map(char::to_lowercase);
        let one = small.next().filter(|_| small.next().is_none());
        chars::push(&mut out, one.map_or(c, u32::from));
    }
    out
}

// Returns: ``text`` in composed letters (NFC).
pub fn composed(text: &Text) -> Text {
    if text.as_ref().is_ascii() {
        return text.clone();
    }
    let mut out = Text::default();
    for piece in text.as_ref().utf8_chunks() {
        out.push(crate::pyre::normal("NFC", piece.valid()).as_ref());
        out.push(piece.invalid());
    }
    out
}

fn norm_of(text: &Text) -> Text {
    let text = composed(text);
    let bare = chars::lstrip(chars::strip(text.as_ref()), chars::one_of("@"));
    Text::part(&low(bare))
}

// Returns: ``text`` as @ names are compared: composed letters (NFC), lower case, no "@" before it.
#[pyfunction]
fn norm(text: &Any<'_>) -> PyResult<Text> {
    Ok(norm_of(&crate::data::text(text)?))
}

// Returns: Whether ``c`` is a letter, a digit or a mark.
fn is_letter(c: u32) -> bool {
    chars::is_alnum(c) || chars::is_mark(c)
}

fn default_of(name: &Text) -> Text {
    let mut out = Vec::new();
    for (_, c) in chars::each(norm_of(name).as_ref()) {
        if is_letter(c) {
            chars::push(&mut out, c);
        } else if out.last() != Some(&b'-') {
            out.push(b'-');
        }
    }
    let dash = || chars::one_of("-");
    let kept = chars::cut(chars::rstrip(chars::lstrip(&out, dash()), dash()), MAX);
    let kept = Text::part(chars::rstrip(kept, dash()));
    if kept.is_empty() {
        NAMELESS.into()
    } else if RESERVED.iter().any(|r| kept.is(r)) {
        joined(&[&kept, &"-agent"])
    } else {
        kept
    }
}

// Returns: The @ name an agent named ``name`` has of its own (harness.haskap_agents.handles.default).
#[pyfunction]
fn default(name: &Any<'_>) -> PyResult<Text> {
    Ok(default_of(&crate::data::text(name)?))
}

// Returns: ``want`` when it is not in ``taken``, else "want-2", "want-3" and so on (MAX at most).
#[pyfunction]
fn free(want: Text, taken: HashSet<Text>) -> Text {
    free_of(&want, &taken)
}

fn free_of(want: &Text, taken: &HashSet<Text>) -> Text {
    let mut n = 2;
    let mut got = want.clone();
    while taken.contains(&got) {
        let end = format!("-{n}");
        let kept = chars::cut(want.as_ref(), MAX - end.len());
        got = joined(&[&chars::rstrip(kept, chars::one_of("-")), &end]);
        n += 1;
    }
    got
}

// Returns: Every agent with its @ name: ``guests`` (id, name, the @ name of its own, the one the person chose), then
//   ``mine``, the person's own (id, name, the one the person chose). The chosen ones come first, then each other's
//   own, made free.
#[pyfunction]
fn made<'py>(
    py: Python<'py>,
    guests: Vec<(Text, Text, Text, Text)>,
    mine: Vec<(Text, Text, Text)>,
) -> PyResult<Bound<'py, PyTuple>> {
    let mut taken: HashSet<Text> = RESERVED.iter().map(|r| (*r).into()).collect();
    for (id, _, of_its_own, _) in &guests {
        taken.extend([id.clone(), of_its_own.clone()]);
    }
    let rows: Vec<_> = guests
        .into_iter()
        .map(|(id, name, d, set)| (id, name, d, set, false))
        .chain(mine.into_iter().map(|(id, name, set)| {
            let d = default_of(&name);
            (id, name, d, set, true)
        }))
        .collect();
    let mut got: std::collections::HashMap<Text, Text> = Default::default();
    for (id, _, d, set, own) in &rows {
        let h = norm_of(set);
        if !h.is_empty() && (!taken.contains(&h) || (!own && (h == *id || h == *d))) {
            got.insert(id.clone(), h.clone());
            taken.insert(h);
        }
    }
    for (id, _, d, _, own) in &rows {
        if !got.contains_key(id) {
            let h = if *own { free_of(d, &taken) } else { d.clone() };
            got.insert(id.clone(), h.clone());
            taken.insert(h);
        }
    }
    let all: Vec<_> = rows
        .into_iter()
        .map(|(id, name, _, _, own)| {
            let handle = got.get(&id).cloned().unwrap_or_default();
            Bound::new(py, Named::new(id, name, handle, own))
        })
        .collect::<PyResult<_>>()?;
    PyTuple::new(py, all)
}

// ----------------------------------------------------------------- who has which

// Returns: Every agent of this Haskap (harness.haskap_agents.handles.every, which keeps the list).
pub fn every(py: Python<'_>) -> PyResult<Vec<Agent<'_>>> {
    call(py, "harness.haskap_agents.handles", "every", ())?.extract()
}

fn of_id<'a, 'py>(id: &Text, all: &'a [Agent<'py>]) -> Option<&'a Agent<'py>> {
    all.iter().find(|a| a.get().id == *id)
}

// Returns: Agent ``aid``'s @ name (without the @) of those of ``all``, "" for one that is none of them.
#[pyfunction]
fn of(aid: &Any<'_>, all: Vec<Agent<'_>>) -> Text {
    let id: Option<Text> = aid.extract().ok();
    let found = id.and_then(|id| of_id(&id, &all).map(|a| a.get().handle.clone()));
    found.unwrap_or_default()
}

// Returns: Whether record ``doc`` is a mirror of a chat on a teammate's Haskap (harness.crews).
pub fn theirs(doc: Option<&Dict<'_>>) -> PyResult<bool> {
    let crew = doc.map(|d| some(d, "crew")).transpose()?.flatten();
    let role = crew.map(|c| c.call_method1("get", ("role",))).transpose()?;
    Ok(role.is_some_and(|r| is(&r, "member")))
}

// Returns: What a guest's ``row`` in the conversation of record ``doc`` is called with an @, ``all`` being every agent
//   (harness.haskap_agents.handles.of_row).
pub fn row_name(row: &Dict<'_>, doc: Option<&Dict<'_>>, all: &[Agent<'_>]) -> PyResult<Text> {
    let kept = norm_of(&text_at(row, "handle")?);
    let now =
        of_id(&text_at(row, "id")?, all).map_or_else(Text::default, |a| a.get().handle.clone());
    let (first, then) = if theirs(doc)? {
        (kept, now)
    } else {
        (now, kept)
    };
    if !first.is_empty() {
        return Ok(first);
    }
    if !then.is_empty() {
        return Ok(then);
    }
    let name = text_at(row, "name")?;
    Ok(default_of(&if name.is_empty() {
        text_at(row, "id")?
    } else {
        name
    }))
}

#[pyfunction]
#[pyo3(signature = (row, doc = None))]
fn of_row(row: &Dict<'_>, doc: Option<&Dict<'_>>) -> PyResult<Text> {
    row_name(row, doc, &every(row.py())?)
}

// Returns: Why agent ``aid`` cannot be called ``handle``: None when it can (or for no name at all), else which reason
//   ("form", "long", "kept", "taken"), the @ name, and the name of the agent that has it.
#[pyfunction]
fn problem(aid: &Any<'_>, handle: &Any<'_>) -> PyResult<Option<(&'static str, Text, Text)>> {
    let h = norm(handle)?;
    if h.is_empty() {
        return Ok(None);
    }
    let why = |why: &'static str| Ok(Some((why, h.clone(), Text::default())));
    if !is_one(&h) {
        return why("form");
    }
    if chars::len(h.as_ref()) > MAX {
        return why("long");
    }
    if RESERVED.iter().any(|r| h.is(r)) {
        return why("kept");
    }
    let id: Option<Text> = aid.extract().ok();
    let has = holder(id.as_ref(), &h, &every(aid.py())?);
    Ok(has.map(|name| ("taken", h.clone(), name)))
}

// Returns: Whether ``h`` is made as an @ name is: of the characters one has, with a letter or digit in it.
fn is_one(h: &Text) -> bool {
    let all = || chars::each(h.as_ref()).map(|(_, c)| c);
    all().all(|c| in_name(c, true)) && all().any(chars::is_alnum)
}

// Returns: The name of the agent of ``all``, not ``aid``, that ``h`` already names.
fn holder(aid: Option<&Text>, h: &Text, all: &[Agent<'_>]) -> Option<Text> {
    let has = |a: &Named| default_of(&a.name) == *h || a.forms.contains(h);
    let mut others = all.iter().map(|a| a.get()).filter(|a| Some(&a.id) != aid);
    others.find(|a| has(a)).map(|a| a.name.clone())
}

// Returns: The @ name a new agent ``aid`` takes from ``want`` (harness.haskap_agents.handles.fit).
#[pyfunction]
fn fit(aid: &Any<'_>, want: &Any<'_>) -> PyResult<Text> {
    let h = Text::part(chars::cut(norm(want)?.as_ref(), MAX));
    if !is_one(&h) || RESERVED.iter().any(|r| h.is(r)) {
        return Ok(Text::default());
    }
    let (id, all): (Option<Text>, _) = (aid.extract().ok(), every(aid.py())?);
    let mut taken = HashSet::new();
    loop {
        let got = free_of(&h, &taken);
        // (What ``problem`` says of it, but for the texts: cut to a length it stays one word.)
        let refused = !is_one(&got)
            || RESERVED.iter().any(|r| got.is(r))
            || holder(id.as_ref(), &norm_of(&got), &all).is_some();
        if !refused {
            return Ok(got);
        }
        taken.insert(got);
    }
}

// ----------------------------------------------------------------- reading them in text

// Returns: The forms an agent answers to with an @ before them, best first: its @ name, its full name (unless that
//   is @all's, Haskap's or yours), its id, and its name written as one word.
fn forms_of(id: &Text, name: &Text, handle: &Text) -> Vec<Text> {
    let mut name = norm_of(&name.squeezed());
    let mut bare = Vec::new();
    for (_, c) in chars::each(name.as_ref()).filter(|(_, c)| chars::is_word(*c)) {
        chars::push(&mut bare, c);
    }
    if RESERVED.iter().any(|r| bare == r.as_bytes()) {
        name = Text::default();
    }
    let one = name.without(" ");
    let mut out: Vec<Text> = vec![];
    for f in [
        handle.clone(),
        name,
        Text::part(&chars::lowered(id.as_ref())),
        one,
    ] {
        if !f.is_empty() && !out.contains(&f) {
            out.push(f);
        }
    }
    out
}

#[pyfunction]
fn forms<'py>(py: Python<'py>, a: &Agent<'py>) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, &a.get().forms)
}

// One place in a text where an agent is called with an @: where it begins and ends, in bytes and in characters,
// and which of the agents it is.
pub struct Call {
    pub bytes: (usize, usize),
    pub chars: (usize, usize),
    pub who: usize,
}

// Returns: Where ``text`` (in composed letters) calls one of ``people`` with an @, in order
//   (harness.haskap_agents.handles.spans).
pub fn calls(text: &Text, people: &[Agent<'_>]) -> Vec<Call> {
    let mut out: Vec<Call> = vec![];
    let text = text.as_ref();
    if !text.contains(&b'@') {
        return out;
    }
    let small = low(text);
    let mut before = None;
    // (Each character of ``text`` with the one in the same place of ``small``.)
    let both = chars::each(text).zip(chars::each(&small)).enumerate();
    for (n, ((at, c), (at_small, _))) in both {
        let starts = c == 0x40 && !before.is_some_and(|b| b == 0x40 || in_name(b, false));
        before = Some(c);
        if !starts {
            continue;
        }
        let rest = &small[at_small + 1..];
        // (The longest form, then the best of its agent's, then the first agent: its place and how many characters.)
        let mut best: Option<(usize, usize, usize)> = None;
        for (who, a) in people.iter().enumerate() {
            for (rank, f) in a.get().forms.iter().enumerate() {
                let Some(after) = rest.strip_prefix(f.as_ref()) else {
                    continue;
                };
                if !after.is_empty() && in_name(chars::first(after).0, true) {
                    continue;
                }
                let long = chars::len(f.as_ref());
                if best.is_none_or(|(l, r, _)| long > l || long == l && rank < r) {
                    best = Some((long, rank, who));
                }
            }
        }
        if let Some((long, _, who)) = best {
            let end = at + 1 + chars::at(&text[at + 1..], long);
            out.push(Call {
                bytes: (at, end),
                chars: (n, n + 1 + long),
                who,
            });
        }
    }
    out
}

#[pyfunction]
fn spans<'py>(text: Text, people: &Any<'py>) -> PyResult<Vec<(usize, usize, Agent<'py>)>> {
    let people = agents(people)?;
    let each = calls(&text, &people).into_iter();
    Ok(each
        .map(|c| (c.chars.0, c.chars.1, people[c.who].clone()))
        .collect())
}

fn agents<'py>(people: &Any<'py>) -> PyResult<Vec<Agent<'py>>> {
    people
        .try_iter()?
        .map(|a| Ok(a?.cast_into::<Named>()?))
        .collect()
}

// Returns: ``text`` as spans reads it: composed letters (NFC).
#[pyfunction]
pub fn plain(text: &Any<'_>) -> PyResult<Text> {
    Ok(composed(&crate::data::text(text)?))
}

// Returns: The one of ``people`` that ``name`` names, by its best form, the first of those as good.
pub fn who_is<'a, 'py>(name: &Text, people: &'a [Agent<'py>]) -> Option<&'a Agent<'py>> {
    let n = norm_of(&name.squeezed());
    if n.is_empty() {
        return None;
    }
    let place = |a: &Agent<'_>| a.get().forms.iter().position(|f| *f == n);
    let hits = people.iter().filter_map(|a| Some((place(a)?, a)));
    hits.min_by_key(|(rank, _)| *rank).map(|(_, a)| a)
}

#[pyfunction]
fn named<'py>(name: &Any<'py>, people: &Any<'py>) -> PyResult<Option<Agent<'py>>> {
    Ok(who_is(&crate::data::text(name)?, &agents(people)?).cloned())
}

// Returns: Every agent the chat of record ``doc`` can name (harness.haskap_agents.handles.people).
pub fn all_in<'py>(doc: &Dict<'py>) -> PyResult<Vec<Agent<'py>>> {
    let py = doc.py();
    let mine = theirs(Some(doc))?;
    let all = every(py)?;
    let mut out = if mine { vec![] } else { all.clone() };
    let known = out.len();
    for row in items_at(doc, "guests")? {
        let Some(row) = crate::data::as_dict(&row) else {
            continue;
        };
        let Some(id) = some(&row, "id")? else {
            continue;
        };
        let id = string(&id)?;
        if of_id(&id, &out[..known]).is_some() {
            continue;
        }
        let name = match some(&row, "name")? {
            Some(name) => string(&name)?,
            None => id.clone(),
        };
        let handle = row_name(&row, Some(doc), &all)?;
        out.push(Bound::new(py, Named::new(id, name, handle, false))?);
    }
    Ok(out)
}

#[pyfunction]
fn people<'py>(doc: &Dict<'py>) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(doc.py(), all_in(doc)?)
}

// Returns: The ids of the agents ``text`` calls with an @ in the chat of record ``doc``, each once, in the order
//   called.
#[pyfunction]
pub fn called(doc: &Dict<'_>, text: &Any<'_>) -> PyResult<Vec<Text>> {
    let said = plain(text)?;
    let mut out: Vec<Text> = vec![];
    if said.as_ref().contains(&b'@') {
        let people = all_in(doc)?;
        for c in calls(&said, &people) {
            let id = &people[c.who].get().id;
            if !out.contains(id) {
                out.push(id.clone());
            }
        }
    }
    Ok(out)
}

// Returns: The marks of every script (the vowel signs of Hindi, for one), as a character class's inside.
#[pyfunction]
fn marks() -> String {
    let mut out = String::new();
    for (a, b) in chars::marks(0x300, 0x1EEFF) {
        out.extend(char::from_u32(a));
        if a != b {
            out.push('-');
            out.extend(char::from_u32(b));
        }
    }
    out
}

// What harness/haskap_agents/handles.py calls.
#[pymodule(name = "handles")]
pub mod part {
    #[pymodule_export]
    use super::{
        Named, called, default, fit, forms, free, made, marks, named, norm, of, of_row, people,
        plain, problem, spans,
    };
    #[pymodule_export]
    const MAX: usize = super::MAX;
    #[pymodule_export]
    const NAMELESS: &str = super::NAMELESS;
}
