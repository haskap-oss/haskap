// harness/platform/shared/native/src/crews/mirror.rs
// Purpose: What a crew's host sends its members of the conversation, and what a member's Haskap takes of it: what
//   changed since it was last sent (looked through each time the conversation is saved), a snapshot of all of it, each
//   made to fit one message; and the same read on the other side, where nothing of it is trusted.
// Used by: lib.rs (harness/crews/crew.py, whose header says what a crew's record is).

use pyo3::exceptions::{PyKeyError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

use crate::chars;
use crate::crews::wire::{self, bad};
use crate::data::{self, Any, call, dict, quiet};
use crate::hash;
use crate::py::{Text, joined};
use crate::val::{Dict, PLAIN, TIGHT, Val, dumps, get, get_mut};

// What a member's mirror holds of the lead's conversation, besides its messages: what its plan card, its "In this chat"
// strip and its run panel read. Nothing local to the lead's computer (its connection, files, project folder, spending)
// is sent. Each with the kind of thing it is: one of another kind is left out, so that the page never meets it.
const CONV_FIELDS: [(&str, Kind); 17] = [
    ("task", Kind::Dict),
    ("plan", Kind::Rows),
    ("plan_at", Kind::Number),
    ("plan_history", Kind::Rows),
    ("alternatives", Kind::List),
    ("workflow", Kind::Dict),
    ("workflow_from", Kind::Any),
    ("workflow_task_version", Kind::Any),
    ("workflow_notes", Kind::Any),
    ("guests", Kind::Rows),
    ("cards", Kind::Rows),
    ("questions", Kind::List),
    ("surveys", Kind::Rows),
    ("state", Kind::Text),
    ("request", Kind::Text),
    ("runs", Kind::Rows),
    ("setup", Kind::Dict),
];

#[derive(Clone, Copy)]
enum Kind {
    Any,
    Dict,
    List,
    // A list of objects: what else is in it is left out.
    Rows,
    Number,
    Text,
}

// The most people in one crew, the most messages a snapshot carries (the latest), and the most characters of each.
const MAX_MEMBERS: usize = 12;
const SNAPSHOT_MESSAGES: usize = 400;
const MESSAGE_CHARS: usize = 20_000;
// What of a message stays on the lead's computer.
const KEPT_HERE: [&str; 3] = ["files", "turn_images", "images"];
// What a conversation's fields give up first when a snapshot or a "conv" event is too large for one message: the least
// needed first (the plan, its task and its workflow last).
const SHED_FIELDS: [&str; 10] = [
    "plan_history",
    "runs",
    "workflow_notes",
    "surveys",
    "questions",
    "cards",
    "alternatives",
    "setup",
    "guests",
    "workflow",
];
// What is left of them last.
const LAST_FIELDS: [&str; 4] = ["task", "plan", "state", "request"];
// The fields of a message a member's mirror reads (read_message), kept when one is too large.
const MESSAGE_KEYS: [&str; 18] = [
    "who",
    "text",
    "at",
    "from",
    "name",
    "guest",
    "stop",
    "floor",
    "turn",
    "card",
    "mid",
    "agent_name",
    "kind",
    "spoken",
    "opening",
    "crew_notice",
    "agent_def",
    "say",
];
// Those that are text, and the most characters of each.
const MESSAGE_TEXTS: [(&str, usize); 9] = [
    ("name", 200),
    ("guest", 80),
    ("stop", 40),
    ("floor", 40),
    ("turn", 80),
    ("card", 80),
    ("mid", 40),
    ("agent_name", 80),
    ("kind", 40),
];

fn is_hex(text: &[u8], long: usize) -> bool {
    text.len() == long && text.iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

// Returns: Whether ``id`` is a Crew ID: the hex of an Ed25519 public key.
fn is_person(id: &[u8]) -> bool {
    is_hex(id, 64)
}

// Returns: Whether ``id`` is a person's saved agent (harness.catalog.custom), as a guest of a conversation.
fn is_saved_agent(id: Option<&Val>) -> bool {
    let id = id.and_then(Val::text).unwrap_or_default();
    id.strip_prefix(b"ca-").is_some_and(|id| is_hex(id, 10))
}

fn set(of: &mut Dict, key: &str, value: Val) {
    of.insert(key.into(), value);
}

fn without(of: &mut Dict, key: &str) -> bool {
    of.shift_remove(&crate::val::Key(key.as_bytes())).is_some()
}

// ---------------------------------------------------------------- what is sent

// Returns: ``value`` as JSON has it. What JSON writes as something else (a number as a name, a time) is Python's to say.
fn plain(value: &Any<'_>) -> PyResult<Val> {
    let py = value.py();
    match value.extract::<Val>() {
        Err(e) if e.is_instance_of::<PyTypeError>(py) => {
            let json = py.import("json")?;
            let how = dict!(py, {"default" => py.get_type::<PyString>()});
            let text = json.call_method("dumps", (value,), Some(&how))?;
            json.call_method1("loads", (text,))?.extract()
        }
        read => read,
    }
}

// Returns: The sha256 of ``value`` as JSON (sorted keys).
fn fingerprint(value: &Val) -> String {
    hash::hex(&hash::sha256(&dumps(value, PLAIN.sorted())))
}

// Returns: How many bytes ``value`` takes as JSON on the wire.
fn size_of(value: &Val) -> usize {
    let text = dumps(value, TIGHT.as_is());
    // (Half of an emoji, three bytes here, goes as \ud83d.)
    let halves = memchr::memchr_iter(0xed, &text)
        .filter(|at| text[*at..].get(1).is_some_and(|b| *b >= 0xa0));
    text.len() + 3 * halves.count()
}

// The person whose Haskap holds the conversation: {"id", "name"}.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Host {
    id: Text,
    name: Text,
}

// Returns: Message ``msg`` as a member's mirror gets it: a person's names who said it (the host's person's own carry
//   their id), and long text is cut.
fn outgoing(msg: &Any<'_>, host: &Host) -> PyResult<Val> {
    let mut out = Dict::new();
    for (key, value) in msg.cast::<PyDict>()?.iter() {
        if !KEPT_HERE.iter().any(|k| data::is(&key, k)) {
            out.insert(data::string(&key)?, plain(&value)?);
        }
    }
    let who = |out: &Dict, name: &str| get(out, "who").is_some_and(|w| w.is(name));
    let has = |out: &Dict, key: &str| get(out, key).is_some_and(Val::truthy);
    if who(&out, "person") && !has(&out, "from") {
        set(&mut out, "from", Val::Str(host.id.clone()));
        set(&mut out, "name", Val::Str(host.name.clone()));
    }
    if who(&out, "guest") && is_saved_agent(get(&out, "guest")) {
        // (One of the host's own saved agents: shown to the others as theirs, "Ray's Reviewer".)
        let name = match has(&out, "name") {
            true => crate::val::word(get(&out, "name"))?,
            false => "Agent".into(),
        };
        let shown = joined(&[&host.name, &"'s ", &name]);
        set(
            &mut out,
            "agent_name",
            Val::str(chars::cut(shown.as_ref(), 80)),
        );
    }
    shorten(&mut out, MESSAGE_CHARS);
    Ok(Val::Dict(out))
}

// Cuts message ``msg``'s text to ``most`` characters where it is longer.
fn shorten(msg: &mut Dict, most: usize) {
    if let Some(Val::Str(text)) = get_mut(msg, "text")
        && chars::len(text.as_ref()) > most
    {
        *text = joined(&[&chars::cut(text.as_ref(), most), &" …"]);
    }
}

// Returns: The conversation fields a mirror holds from the lead's record ``conv``.
fn fields_of(conv: &data::Dict<'_>) -> PyResult<Val> {
    let py = conv.py();
    let mut out = Dict::new();
    for (key, _) in CONV_FIELDS {
        let Some(value) = conv.get_item(key)? else {
            continue;
        };
        let mut read = plain(&value)?;
        if let ("guests", Val::List(rows)) = (key, &mut read) {
            for (row, was) in rows.iter_mut().zip(value.try_iter()?) {
                let Val::Dict(row) = row else {
                    continue;
                };
                // (The @ name it has now: the person may have changed it since it joined.)
                let handle = call(py, "harness.haskap_agents.handles", "of_row", (was?,))?;
                set(row, "handle", handle.extract()?);
                let id = get(row, "id").filter(|id| is_saved_agent(Some(id)));
                if let Some(id) = id.cloned() {
                    // (What Save a copy imports on a member's Haskap: no id, history, model chain or authorization; the
                    // import checks it again. An agent that cannot be exported is not offered.)
                    let agent = quiet(
                        py,
                        call(py, "harness.catalog.custom", "export_agent", (id,)),
                    )?;
                    let agent = agent.map(|a| plain(&a)).transpose()?;
                    set(row, "agent_def", agent.unwrap_or_default());
                }
            }
        }
        set(&mut out, key, read);
    }
    Ok(Val::Dict(out))
}

// Returns: What crew ``doc`` has for ``key``, ``other`` where that is nothing to Python.
fn or(doc: &data::Dict<'_>, key: &str, other: Val) -> PyResult<Val> {
    data::some(doc, key)?.map_or(Ok(other), |v| plain(&v))
}

fn need<'py>(of: &data::Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    of.get_item(key)?
        .ok_or_else(|| PyKeyError::new_err(key.to_string()))
}

fn messages<'py>(conv: &data::Dict<'py>) -> PyResult<Vec<Any<'py>>> {
    data::items_at(conv, "messages")
}

// Makes event ``ev`` fit ``budget`` bytes: a snapshot or a "conv" event gives up fields, then the run, until they take
//   at most half of it, and a snapshot then keeps as many of its latest messages as fit (the others counted in
//   "skipped"); a "msg" event keeps only what a mirror reads, then leaves out an agent's definition and cuts its text.
//   What was given up is named in "trimmed". The smallest form of each fits.
fn cut_to(ev: &mut Val, budget: usize) -> PyResult<()> {
    let Val::Dict(out) = ev else {
        return Ok(());
    };
    let mut trimmed: Vec<Text> = Vec::new();
    for t in crate::val::each_of(get(out, "trimmed"))? {
        trimmed.push(crate::val::text_of(t)?);
    }
    // (As size_of has it.)
    let size = |out: &mut Dict| {
        let whole = Val::Dict(std::mem::take(out));
        let size = size_of(&whole);
        if let Val::Dict(whole) = whole {
            *out = whole;
        }
        size
    };
    let is = |out: &Dict, k: &str| get(out, "k").is_some_and(|v| v.is(k));
    let is_snapshot = is(out, "snapshot");
    if is_snapshot || is(out, "conv") {
        let mut msgs = Vec::new();
        if is_snapshot
            && let Some(Val::List(all)) = out.insert("messages".into(), Val::List(vec![]))
        {
            msgs = all;
        }
        let half = if is_snapshot { budget / 2 } else { budget };
        let fields = |out: &mut Dict, key: &str| match get_mut(out, "fields") {
            Some(Val::Dict(fields)) => without(fields, key),
            _ => false,
        };
        for key in SHED_FIELDS {
            if size(out) <= half {
                break;
            }
            if fields(out, key) {
                trimmed.push(key.into());
            }
        }
        if is_snapshot && size(out) > half && get(out, "run").is_some_and(|r| *r != Val::None) {
            set(out, "run", Val::None);
            trimmed.push("run".into());
        }
        if size(out) > half {
            // (Still too large: the plan's own fields, cut to what a card needs least.)
            if let Some(Val::Dict(fields)) = get_mut(out, "fields") {
                fields.retain(|key, _| {
                    let stays = LAST_FIELDS.iter().any(|last| key.is(last));
                    if !stays {
                        trimmed.push(key.clone());
                    }
                    stays
                });
            }
        }
        if size(out) > half {
            fields(out, "plan");
            trimmed.push("plan".into());
        }
        if is_snapshot {
            let mut room = budget.checked_sub(size(out) + 64);
            let mut from = msgs.len();
            while let Some(left) = room
                && from > 0
            {
                room = left.checked_sub(size_of(&msgs[from - 1]) + 1);
                from -= usize::from(room.is_some());
            }
            if from > 0 {
                let skipped = crate::providers::kept::int(get(out, "skipped"))?;
                set(out, "skipped", Val::Int(skipped + from as i64));
                trimmed.push("messages".into());
            }
            set(out, "messages", Val::List(msgs.split_off(from)));
        }
    } else if is(out, "msg")
        && let Some(Val::Dict(msg)) = get_mut(out, "msg")
    {
        let mut had = std::mem::take(msg);
        for key in MESSAGE_KEYS {
            if let Some(value) = get_mut(&mut had, key) {
                set(msg, key, std::mem::take(value));
            }
        }
        if size(out) > budget {
            if let Some(Val::Dict(msg)) = get_mut(out, "msg") {
                without(msg, "agent_def");
            }
            trimmed.push("agent_def".into());
        }
        if size(out) > budget
            && let Some(Val::Dict(msg)) = get_mut(out, "msg")
            && get(msg, "text").is_some_and(|t| t.text().is_some())
        {
            let text = crate::val::word(get(msg, "text"))?;
            let text = joined(&[&chars::cut(text.as_ref(), 4000), &" …"]);
            set(msg, "text", Val::Str(text));
            trimmed.push("text".into());
        }
    }
    if !trimmed.is_empty() {
        trimmed.sort_unstable();
        trimmed.dedup();
        let trimmed = trimmed.into_iter().map(Val::Str).collect();
        set(out, "trimmed", Val::List(trimmed));
    }
    Ok(())
}

// Returns: ``ev`` and how many bytes it takes, ``ev`` made to fit ``budget`` of them where it is larger.
fn fitted<'py>(ev: Any<'py>, budget: usize) -> PyResult<(Any<'py>, usize)> {
    let mut read = plain(&ev)?;
    let size = size_of(&read);
    if size <= budget {
        return Ok((ev, size));
    }
    cut_to(&mut read, budget)?;
    Ok(((&read).into_pyobject(ev.py())?, size_of(&read)))
}

// ---------------------------------------------------------------- what is received

// Returns: ``raw`` as an object. Errors: BadMessage saying ``why``.
fn object<'py>(raw: &Any<'py>, why: &str) -> PyResult<data::Dict<'py>> {
    data::as_dict(raw).ok_or_else(|| bad(why))
}

// Returns: What ``of`` has for ``key`` where that is an object, an empty one for all else.
fn inner<'py>(of: &data::Dict<'py>, key: &str) -> PyResult<data::Dict<'py>> {
    let found = of.get_item(key)?.and_then(|v| data::as_dict(&v));
    Ok(found.unwrap_or_else(|| PyDict::new(of.py())))
}

// Returns: The ids in ``of[key]`` that ``is_one`` takes, as many as a crew may have people.
fn ids(of: &data::Dict<'_>, key: &str, is_one: impl Fn(&Text) -> bool) -> PyResult<Vec<Text>> {
    let mut out = vec![];
    for id in data::items_at(of, key)? {
        if id.is_instance_of::<PyString>() {
            out.push(id.extract()?);
        }
    }
    out.retain(is_one);
    out.truncate(MAX_MEMBERS);
    Ok(out)
}

// Returns: A crew line's saying ({"t", "v"}) checked: its English at most 600 characters; at most 12 values, each a word
//   or number (at most 400 characters), a saying, or a list of at most 12 sayings; nested at most 3 deep.
// Errors: BadMessage for one that is not.
fn saying<'py>(raw: &Any<'py>, depth: usize) -> PyResult<data::Dict<'py>> {
    let py = raw.py();
    let of = data::as_dict(raw).filter(|_| depth <= 3);
    let words = match &of {
        Some(of) => of.get_item("t")?.filter(|t| t.is_instance_of::<PyString>()),
        None => None,
    };
    let (Some(of), Some(words)) = (of, words.filter(|t| t.len().is_ok_and(|n| n <= 600))) else {
        return Err(bad("a saying must be {t, v}"));
    };
    let values = match of.get_item("v")?.filter(|v| !v.is_none()) {
        Some(values) => data::as_dict(&values).filter(|v| v.len() <= 12),
        None => Some(PyDict::new(py)),
    };
    let values = values.ok_or_else(|| bad("a saying's values must be an object"))?;
    let out = PyDict::new(py);
    for (key, value) in values.iter() {
        let name: Option<Text> = key.extract().ok();
        let is_name = name.is_some_and(|n| {
            let (long, is_word) = (chars::len(n.as_ref()), |(_, c)| chars::is_word(c));
            (1..=30).contains(&long) && chars::each(n.as_ref()).all(is_word)
        });
        if !is_name {
            return Err(bad("a saying's value has no name"));
        }
        let list = value.cast::<PyList>().ok().filter(|l| l.len() <= 12);
        let is_bool = value.is_instance_of::<PyBool>();
        if !is_bool && (value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>()) {
            out.set_item(key, value)?;
        } else if value.is_instance_of::<PyString>() {
            let text: Text = value.extract()?;
            out.set_item(key, Text::part(chars::cut(text.as_ref(), 400)))?;
        } else if value.is_instance_of::<PyDict>() {
            out.set_item(key, saying(&value, depth + 1)?)?;
        } else if let Some(list) = list {
            let all: PyResult<Vec<_>> = list.iter().map(|one| saying(&one, depth + 1)).collect();
            out.set_item(key, all?)?;
        } else {
            return Err(bad("a saying's value must be words, a number or a saying"));
        }
    }
    Ok(dict!(py, {"t" => words, "v" => out}))
}

#[pymodule(name = "crew_mirror")]
pub mod part {
    use super::*;

    #[pymodule_export]
    const MAX_MEMBERS: usize = super::MAX_MEMBERS;
    #[pymodule_export]
    const SNAPSHOT_MESSAGES: usize = super::SNAPSHOT_MESSAGES;

    // Returns: The names of the conversation's fields a mirror holds.
    #[pyfunction]
    fn field_names() -> Vec<&'static str> {
        CONV_FIELDS.iter().map(|(name, _)| *name).collect()
    }

    #[pyfunction]
    fn conv_fields(conv: data::Dict<'_>) -> PyResult<Val> {
        fields_of(&conv)
    }

    // Returns: (events, fingerprints, conv fingerprint): what changed in the lead's conversation ``conv`` since crew
    //   ``doc`` last sent it.
    #[pyfunction]
    fn changes<'py>(
        doc: data::Dict<'py>,
        conv: data::Dict<'py>,
        host: Host,
    ) -> PyResult<(Vec<data::Dict<'py>>, Vec<String>, String)> {
        let py = doc.py();
        let old = data::items_at(&doc, "fingerprints")?;
        let (mut events, mut prints) = (vec![], vec![]);
        for (i, msg) in messages(&conv)?.iter().enumerate() {
            let out = outgoing(msg, &host)?;
            let print = fingerprint(&out);
            if !old.get(i).is_some_and(|was| data::is(was, &print)) {
                events.push(dict!(py, {"k" => "msg", "i" => i, "msg" => out}));
            }
            prints.push(print);
        }
        let fields = fields_of(&conv)?;
        let print = fingerprint(&fields);
        if !doc
            .get_item("conv_fingerprint")?
            .is_some_and(|was| data::is(&was, &print))
        {
            events.push(dict!(py, {"k" => "conv", "fields" => fields}));
        }
        Ok((events, prints, print))
    }

    // Returns: Crew ``doc`` as its members' Haskaps hold it; ``no_votes``: the yes of a plan nobody waits for.
    #[pyfunction]
    fn public<'py>(doc: data::Dict<'py>, no_votes: Val) -> PyResult<data::Dict<'py>> {
        let py = doc.py();
        let mut members = vec![];
        for m in data::items_at(&doc, "members")? {
            let m = m.cast_into::<PyDict>()?;
            members.push(dict!(py, {"id" => need(&m, "id")?, "name" => need(&m, "name")?}));
        }
        let nobody = dict!(py, {"all" => false, "people" => PyList::empty(py)});
        Ok(dict!(py, {
            "id" => need(&doc, "id")?,
            "name" => need(&doc, "name")?,
            "host" => need(&doc, "host")?,
            "lead" => need(&doc, "lead")?,
            "members" => members,
            "rules" => or(&doc, "rules", Val::Dict(Dict::new()))?,
            "pause" => or(&doc, "pause", nobody.extract()?)?,
            "votes" => or(&doc, "votes", no_votes)?,
        }))
    }

    // Returns: A snapshot event of the lead's crew ``doc`` (``crew``: public() of it) and conversation ``conv``.
    #[pyfunction]
    fn snapshot<'py>(
        doc: data::Dict<'py>,
        crew: data::Dict<'py>,
        conv: data::Dict<'py>,
        host: Host,
    ) -> PyResult<data::Dict<'py>> {
        let all = messages(&conv)?;
        let skipped = all.len().saturating_sub(super::SNAPSHOT_MESSAGES);
        let sent: PyResult<Vec<Val>> = all[skipped..].iter().map(|m| outgoing(m, &host)).collect();
        let out = dict!(doc.py(), {
            "k" => "snapshot",
            "crew" => crew,
            "skipped" => skipped,
            "messages" => sent?,
            "fields" => fields_of(&conv)?,
            "run" => doc.get_item("run")?.map(|run| plain(&run)).transpose()?,
        });
        if doc
            .get_item("state")?
            .is_some_and(|s| data::is(&s, "ended"))
        {
            out.set_item("ended", true)?;
        }
        Ok(out)
    }

    #[pyfunction]
    #[pyo3(name = "size_of")]
    fn size(value: Any<'_>) -> PyResult<usize> {
        Ok(size_of(&plain(&value)?))
    }

    // Returns: Event ``ev`` made to fit ``budget`` bytes (``ev`` itself when it does).
    #[pyfunction]
    fn fit(ev: Any<'_>, budget: usize) -> PyResult<Any<'_>> {
        Ok(fitted(ev, budget)?.0)
    }

    // Returns: ``events``, each made to fit, in batches of at most ``budget`` bytes each, in order.
    #[pyfunction]
    fn batches<'py>(events: Vec<Any<'py>>, budget: usize) -> PyResult<Vec<Vec<Any<'py>>>> {
        let (mut out, mut used) = (vec![], 0);
        for ev in events {
            let (ev, size) = fitted(ev, budget)?;
            match out.last_mut() {
                Some(batch) if used + size < budget => {
                    Vec::push(batch, ev);
                    used += size + 1;
                }
                _ => {
                    out.push(vec![ev]);
                    used = size + 1;
                }
            }
        }
        Ok(out)
    }

    // Returns: The crew part of a message checked, as public() has it.
    // Errors: BadMessage; harness.crews.store.CrewsError for a crew without a name.
    #[pyfunction]
    fn read_public<'py>(raw: Any<'py>) -> PyResult<data::Dict<'py>> {
        let py = raw.py();
        let raw = object(&raw, "crew must be an object")?;
        let is_crew = |id: &[u8]| id.strip_prefix(b"crew-").is_some_and(|id| is_hex(id, 16));
        let id = wire::token(&raw, "id", is_crew)?;
        let name = wire::text(&raw, "name", 200, None)?;
        let name = call(py, "harness.crews.crew", "clean_name", (name,))?;
        let host = wire::token(&raw, "host", is_person)?;
        let lead = wire::token(&raw, "lead", is_person)?;
        let (mut here, members) = (Vec::<Text>::new(), PyList::empty(py));
        for m in wire::items(&raw, "members", super::MAX_MEMBERS, None)?.iter() {
            let m = object(&m, "a member must be an object")?;
            let id = wire::token(&m, "id", is_person)?;
            let name = wire::text(&m, "name", 200, Some(PyString::new(py, "").into_any()))?;
            let name = match call(py, "harness.crews.store", "clean_name", (name,)) {
                Err(e) if is_refused(py, &e)? => {
                    PyString::new(py, &String::from_utf8_lossy(&id.as_ref()[..8])).into_any()
                }
                name => name?,
            };
            if !here.contains(&id) {
                members.append(dict!(py, {"id" => &id, "name" => name}))?;
                here.push(id);
            }
        }
        if !here.contains(&lead) || !here.contains(&host) {
            return Err(bad("the host and the lead must be members"));
        }
        let rules = call(
            py,
            "harness.crews.rules",
            "checked",
            (raw.get_item("rules")?,),
        )?;
        let (pause, votes) = (inner(&raw, "pause")?, inner(&raw, "votes")?);
        let all = pause
            .get_item("all")?
            .is_some_and(|v| data::is_bool(&v, true));
        let people = ids(&pause, "people", |id| is_person(id.as_ref()))?;
        let version = data::whole(votes.get_item("version")?).and_then(|v| v.extract::<i64>().ok());
        let who = |key: &str| ids(&votes, key, |id| here.contains(id));
        let votes = dict!(py, {
            "version" => version.filter(|v| (0..1_000_000).contains(v)).unwrap_or(0),
            "needed" => who("needed")?,
            "yes" => who("yes")?,
        });
        Ok(dict!(py, {
            "id" => id,
            "name" => name,
            "host" => host,
            "lead" => lead,
            "members" => members,
            "rules" => rules.get_item(0)?,
            "pause" => dict!(py, {"all" => all, "people" => people}),
            "votes" => votes,
        }))
    }

    // Returns: Whether ``e`` is a refusal of Crews' own.
    fn is_refused(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
        let class = py.import("harness.crews.store")?.getattr("CrewsError")?;
        e.value(py).is_instance(&class)
    }

    // Returns: A mirrored message checked: only the fields Haskap's page reads, as their types. Errors: BadMessage.
    #[pyfunction]
    fn read_message<'py>(raw: Any<'py>, now: f64) -> PyResult<data::Dict<'py>> {
        let py = raw.py();
        let raw = object(&raw, "a message must be an object")?;
        let is_who = |w: &[u8]| {
            (1..=20).contains(&w.len()) && w.iter().all(|b| matches!(b, b'a'..=b'z' | b'_'))
        };
        let who = wire::token(&raw, "who", is_who)?;
        // (A time from another computer's clock: kept within a day of this one's.)
        let at = wire::number(&raw, "at", Some(PyFloat::new(py, 0.0).into_any()))?;
        let none = Some(PyString::new(py, "").into_any());
        let out = dict!(py, {
            "who" => who,
            "text" => wire::text(&raw, "text", MESSAGE_CHARS + 10, none)?,
            "at" => at.max(0.0).min(now + 86_400.0),
        });
        if raw.contains("from")? {
            out.set_item("from", wire::token(&raw, "from", is_person)?)?;
        }
        for (key, most) in MESSAGE_TEXTS {
            if raw
                .get_item(key)?
                .is_some_and(|v| v.is_instance_of::<PyString>())
            {
                out.set_item(key, wire::text(&raw, key, most, None)?)?;
            }
        }
        for key in ["spoken", "opening", "crew_notice"] {
            if raw.get_item(key)?.is_some_and(|v| data::is_bool(&v, true)) {
                out.set_item(key, true)?;
            }
        }
        if let Some(agent) = raw
            .get_item("agent_def")?
            .filter(|a| a.is_instance_of::<PyDict>())
        {
            // (What "Save a copy" imports, checked for its size only: the import checks it as any other.)
            let agent = plain(&agent)?;
            if dumps(&agent, PLAIN).len() > 200_000 {
                return Err(bad("an agent definition is at most 200 kB"));
            }
            out.set_item("agent_def", agent)?;
        }
        // (A crew line as its English and values, so that it is shown in this person's language; one that is not well
        // formed is left out: the line's text stays.)
        if let Some(say) = raw.get_item("say")?.filter(|s| !s.is_none()) {
            let bad = py.import("harness.crews.wire")?.getattr("BadMessage")?;
            match saying(&say, 0) {
                Err(e) if e.value(py).is_instance(&bad)? => {}
                say => out.set_item("say", say?)?,
            }
        }
        Ok(out)
    }

    #[pyfunction]
    fn read_saying<'py>(raw: Any<'py>) -> PyResult<data::Dict<'py>> {
        saying(&raw, 0)
    }

    // Returns: The conversation fields of a "conv" event or snapshot, only those a mirror holds, each of its kind (they
    //   are shown, never run). Errors: BadMessage.
    #[pyfunction]
    fn read_fields<'py>(raw: Any<'py>) -> PyResult<data::Dict<'py>> {
        let py = raw.py();
        let raw = object(&raw, "fields must be an object")?;
        let out = PyDict::new(py);
        for (key, kind) in CONV_FIELDS {
            let Some(value) = raw.get_item(key)? else {
                continue;
            };
            let is_kept = match kind {
                Kind::Any => true,
                Kind::Dict => value.is_instance_of::<PyDict>(),
                Kind::List => value.is_instance_of::<PyList>(),
                Kind::Text => value.is_instance_of::<PyString>(),
                Kind::Number => {
                    let is_number =
                        value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>();
                    is_number && !value.is_instance_of::<PyBool>()
                }
                Kind::Rows => {
                    if let Ok(rows) = value.cast::<PyList>() {
                        let rows = rows.iter().filter(|x| x.is_instance_of::<PyDict>());
                        out.set_item(key, PyList::new(py, rows.collect::<Vec<_>>())?)?;
                    }
                    false
                }
            };
            if is_kept {
                out.set_item(key, value)?;
            }
        }
        Ok(out)
    }
}
