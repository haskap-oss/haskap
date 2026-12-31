// harness/platform/shared/native/src/haskap_agents/group_round.rs
// Purpose: Who a message in the group chat asks, who of its agents speaks next and what each is given to read: the
//   waves of a round, the discussion of its agents, and what landed after a turn of Haskap's or a step of a run.
// Used by: harness/haskap_agents/groupchat.py, which runs the turns.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

use super::group_said::{EVENT, JOIN};
use super::say::{count, dict_of, dicts, first, join, say, there, word, words};
use super::{floor, handles};
use crate::chars;
use crate::data::{
    Any, Dict, as_dict, dict, dict_at, is, items_at, quiet, some, string, text_at, text_if,
};
use crate::files::MAX_ARTIFACT;
use crate::py::{Text, is_space};
use crate::record::rows;
use crate::val::{self, Val};

// What each agent in the discussion is shown of the round: its latest messages in full (each cut to CHARS), and
// before them, in short, at most EARLIER more (each its first sentence, cut to EARLIER_CHARS).
const MESSAGES: usize = 8;
const CHARS: usize = 1500;
const EARLIER: usize = 40;
const EARLIER_CHARS: usize = 200;

// ----------------------------------------------------------------- who is asked

// Returns: The invited agents ``text`` @mentions, in the order mentioned.
#[pyfunction]
fn mentioned<'py>(doc: &Dict<'py>, text: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    let mut rows = HashMap::new();
    for row in dicts(doc.get_item("guests")?)? {
        rows.insert(string(&dict_id(&row)?)?, row);
    }
    if rows.is_empty() {
        return Ok(vec![]);
    }
    let called = handles::called(doc, text)?;
    Ok(called.iter().filter_map(|id| rows.remove(id)).collect())
}

// Returns: ``row.get("id")``, Python's None for none.
fn dict_id<'py>(row: &Dict<'py>) -> PyResult<Any<'py>> {
    let id = row.get_item("id")?;
    Ok(id.unwrap_or_else(|| row.py().None().into_bound(row.py())))
}

// Returns: Whether the person's ``text`` says @all to the agents of ``doc``'s chat. A longer name at the same place
//   wins: "@All Reviewer" is the agent of that name.
#[pyfunction]
fn to_everyone(doc: &Dict<'_>, text: &Any<'_>) -> PyResult<bool> {
    let words = floor::own(&handles::plain(text)?);
    let spots = floor::everyone_in(&words);
    if spots.is_empty() {
        return Ok(false);
    }
    let named = handles::calls(&words, &handles::all_in(doc)?);
    let named: HashSet<usize> = named.iter().map(|c| c.bytes.0).collect();
    Ok(spots.iter().any(|at| !named.contains(at)))
}

// Returns: The invited agents the person's ``text`` asks: those it @mentions, then with @all every other one here.
#[pyfunction]
fn asked<'py>(doc: &Dict<'py>, text: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    let mut rows = mentioned(doc, text)?;
    if to_everyone(doc, text)? {
        for row in dicts(doc.get_item("guests")?)? {
            if !rows.iter().any(|r| r.is(&row)) {
                rows.push(row);
            }
        }
    }
    Ok(rows)
}

// ----------------------------------------------------------------- a round

// Returns: When ``row`` says it was, under ``key`` (0 for no time).
fn at(row: &Dict<'_>, key: &str) -> PyResult<f64> {
    let Some(at) = some(row, key)? else {
        return Ok(0.0);
    };
    // (float(value), which reads a text too.)
    at.extract().or_else(|_| {
        at.py()
            .import("builtins")?
            .call_method1("float", (at,))?
            .extract()
    })
}

// Returns: Whether ``row`` has ``key`` as the text ``what``.
fn has(row: &Dict<'_>, key: &str, what: &str) -> PyResult<bool> {
    Ok(row.get_item(key)?.is_some_and(|v| is(&v, what)))
}

// Returns: Whether message ``m`` has a word in it.
fn says(m: &Dict<'_>) -> PyResult<bool> {
    let Some(text) = some(m, "text")? else {
        return Ok(false);
    };
    if let Some(text) = text.cast::<PyString>().ok().and_then(|t| t.to_str().ok()) {
        return Ok(!text.trim_start_matches(is_space).is_empty());
    }
    Ok(!string(&text)?.trimmed().is_empty())
}

// One message of a round.
struct Said<'py> {
    at: f64,
    row: Dict<'py>,
}

// Returns: The round's messages in ``doc`` that count (the person's, Haskap's and the agents' words), from the
//   person's message it answers: the last of theirs before it began at ``since``.
fn round_of<'py>(doc: &Dict<'py>, since: f64) -> PyResult<Vec<Said<'py>>> {
    let (mut said, mut start) = (vec![], None::<f64>);
    for m in dicts(doc.get_item("messages")?)? {
        let mine = has(&m, "who", "person")?;
        let counts = mine || has(&m, "who", "planner")? || has(&m, "who", "guest")?;
        if !counts || some(&m, "stop")?.is_some() || !says(&m)? {
            continue;
        }
        let when = at(&m, "at")?;
        if mine && when <= since {
            start = Some(start.map_or(when, |s| s.max(when)));
        }
        said.push(Said { at: when, row: m });
    }
    let start = start.unwrap_or(since);
    said.retain(|m| m.at >= start);
    Ok(said)
}

// Returns: Which agents have something new to read in the round of ``doc`` that began at ``since``: (its id, when it
//   last spoke or heard, what the others said since), of those ``team`` says work with the others. ``last`` is when
//   each last took a turn or heard.
#[pyfunction]
fn going(
    doc: &Dict<'_>,
    since: f64,
    last: HashMap<Text, f64>,
    team: &Any<'_>,
) -> PyResult<Vec<(Text, f64, Text)>> {
    let mut said = vec![];
    for m in round_of(doc, since)? {
        if has(&m.row, "who", "guest")? {
            said.push((m.at, text_if(m.row.get_item("guest")?)?, m.row));
        }
    }
    let mut out = vec![];
    if !said.iter().any(|m| m.0 >= since) {
        return Ok(out);
    }
    for row in items_at(doc, "guests")? {
        let Some(row) = as_dict(&row).filter(|r| matches!(some(r, "id"), Ok(Some(_)))) else {
            continue;
        };
        let id = word(&row, "id")?;
        if !team.call1((&id,))?.is_truthy()? {
            continue;
        }
        let own = said.iter().filter(|m| m.1 == id && m.0 >= since);
        let own = own.map(|m| m.0).fold(since, f64::max);
        let seen = last.get(&id).copied().unwrap_or(own);
        let new = said.iter().filter(|m| m.1 != id && m.0 > seen.max(since));
        let new: Vec<Text> = new
            .map(|m| text_at(&m.2, "text"))
            .collect::<PyResult<_>>()?;
        if !new.is_empty() {
            out.push((id, seen, join(" ", &new)));
        }
    }
    Ok(out)
}

// Returns: ``text`` in one line, cut to its first sentence and to EARLIER_CHARS at a word, "…" after it when cut.
fn in_short(text: &Text) -> Text {
    let words = text.squeezed();
    let all = words.as_ref();
    let ends = all
        .windows(2)
        .position(|w| b".!?".contains(&w[0]) && w[1] == b' ');
    let mut kept = ends.map_or(all, |i| &all[..=i]);
    let short = chars::cut(kept, EARLIER_CHARS);
    if short.len() < kept.len() {
        kept = memchr::memrchr(b' ', short).map_or(short, |i| &short[..i]);
    }
    say!(kept, if kept.len() < all.len() { "…" } else { "" })
}

// Returns: What is shown of each message of the round ``msgs``: the latest MESSAGES in full, EARLIER before them in short,
//   and how many are left out before those.
fn shown<'a, 'py>(msgs: &'a [Dict<'py>]) -> PyResult<(Vec<Shown<'a, 'py>>, usize)> {
    let recent = msgs.len().saturating_sub(MESSAGES);
    let left = recent.saturating_sub(EARLIER);
    let mut out = vec![];
    for (i, m) in msgs.iter().enumerate().skip(left) {
        let text = text_at(m, "text")?;
        out.push(if i < recent {
            (m, true, in_short(&text))
        } else {
            (m, false, first(&text, CHARS))
        });
    }
    Ok((out, left))
}

// A message, whether it is said in short, and its words.
type Shown<'a, 'py> = (&'a Dict<'py>, bool, Text);

// Returns: The round of messages ``shown`` as agent ``aid`` reads it, each "Name: words" (its own as "You").
fn read_by(aid: &str, (msgs, left): &(Vec<Shown<'_, '_>>, usize)) -> PyResult<Text> {
    let who = |m: &Dict<'_>| -> PyResult<Text> {
        if has(m, "who", "guest")? {
            if has(m, "guest", aid)? {
                return Ok("You".into());
            }
            return some(m, "name")?.map_or_else(|| Ok("An agent".into()), |n| string(&n));
        }
        Ok(if has(m, "who", "planner")? {
            "Haskap"
        } else {
            "The person"
        }
        .into())
    };
    let mut out = vec![];
    let earlier = msgs.iter().take_while(|m| m.1).count();
    if earlier > 0 {
        let mut head = Text::from("Earlier in this round, in short");
        if *left > 0 {
            head.push(format!(" ({left} earlier messages left out)"));
        }
        head.push(":");
        out.push(head);
    }
    for (i, (m, short, words)) in msgs.iter().enumerate() {
        if i == earlier && i > 0 {
            out.push("Then, in full:".into());
        }
        out.push(say!(if *short { "- " } else { "" }, who(m)?, ": ", words));
    }
    Ok(join("\n\n", &out))
}

// Returns: The round ``msgs`` as agent ``aid`` reads it: its latest MESSAGES in full, after the earlier ones in short.
#[pyfunction]
fn round_text(msgs: Vec<Dict<'_>>, aid: &str) -> PyResult<Text> {
    read_by(aid, &shown(&msgs)?)
}

// Returns: What each of ``agents`` (its id, name and area) is given when they all read the round of ``doc`` that began
//   at ``since`` at the same time: the round, and who else replies, so a point is left to the agent whose area it is.
#[pyfunction]
fn floor_words(
    doc: &Dict<'_>,
    since: f64,
    agents: Vec<(Text, Text, Text)>,
) -> PyResult<Vec<(Text, Text)>> {
    let msgs: Vec<_> = round_of(doc, since)?.into_iter().map(|m| m.row).collect();
    let msgs = shown(&msgs)?;
    let mut out = vec![];
    for (i, (id, _, _)) in agents.iter().enumerate() {
        let mut others = vec![];
        for (_, name, area) in agents[..i].iter().chain(&agents[i + 1..]) {
            others.push(if area.is_empty() {
                name.clone()
            } else {
                say!(name, " (", area, ")")
            });
        }
        let mut words = read_by(&id.seen(), &msgs)?;
        if !others.is_empty() {
            words.push("\n\nAlso reading this and replying at the same time as you: ");
            words.push(join(", ", &others));
            words.push(
                ". Make a point only when it is in your area more than theirs; one in theirs is theirs to make.",
            );
        }
        out.push((id.clone(), words));
    }
    Ok(out)
}

type Turns = Vec<(Text, Text)>;

// Returns: (the agents of ``queue`` (id, event key) that write at once now, each once; the rest, for the next wave):
//   at most ``cap`` replies in all with the ``done`` ones, unless ``more``; one another agent asked by name answers
//   past the cap.
#[pyfunction]
fn wave(queue: Turns, done: usize, cap: usize, more: bool) -> (Turns, Turns) {
    let (mut now, mut rest) = (Turns::new(), Turns::new());
    for (id, key) in queue {
        if now.iter().any(|(a, _)| *a == id) {
            rest.push((id, key));
        } else if more || key.starts_with("agent:") || done + now.len() < cap {
            now.push((id, key));
        }
    }
    (now, rest)
}

// ----------------------------------------------------------------- what landed

// Returns: The text of plan ``steps`` (each step's entry and what it does), by step number.
#[pyfunction]
fn plan_text<'py>(py: Python<'py>, steps: Option<Any<'py>>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    let steps = steps.map_or_else(|| Ok(vec![]), |s| crate::data::items(&s))?;
    for (i, step) in steps.iter().enumerate() {
        let Some(step) = as_dict(step) else {
            continue;
        };
        let (n, said) = match some(&step, "n")? {
            Some(n) => (count(&n)?, string(&n)?),
            None => (i as i64 + 1, (i + 1).to_string().into()),
        };
        let entry = there(&step, "entry")?;
        let entry = entry.map_or_else(|| Ok("None".into()), |e| string(&e))?;
        let does = text_at(&step, "does")?;
        out.set_item(n, say!("step ", said, " (", entry, "): ", does))?;
    }
    Ok(out)
}

// Returns: The version of the task of ``doc`` (0 without one).
fn version(doc: &Dict<'_>) -> PyResult<i64> {
    some(&dict_at(doc, "task")?, "version")?.map_or(Ok(0), |v| count(&v))
}

// Returns: (plan_text, the task's version) of ``doc``: its plan before a turn of Haskap's, for ``landed``.
#[pyfunction]
fn plan_before<'py>(doc: &Dict<'py>) -> PyResult<(Dict<'py>, i64)> {
    Ok((plan_text(doc.py(), doc.get_item("plan")?)?, version(doc)?))
}

// What landed: (its event key, what an agent joining in is told it is, the words it is given, the text its area is
// matched with, whether the person said it).
type Landed = (Text, &'static str, Text, Text, bool);

// Returns: What landed in ``doc``'s chat with the person's message ``said`` (of the time ``said_at``): the message,
//   Haskap's reply to it, and the steps Haskap changed in the plan since ``before`` (plan_before).
#[pyfunction]
fn landed<'py>(
    doc: &Dict<'py>,
    said: Text,
    said_at: &Any<'py>,
    before: (Dict<'py>, i64),
) -> PyResult<Vec<Landed>> {
    let mut out = vec![(
        say!("msg:", string(said_at)?),
        JOIN,
        said.clone(),
        said,
        true,
    )];
    let from = if said_at.is_truthy()? {
        said_at.extract()?
    } else {
        0.0
    };
    for m in items_at(doc, "messages")?.into_iter().rev() {
        let m = dict_of(m)?;
        if !has(&m, "who", "planner")? || at(&m, "at")? < from || some(&m, "stop")?.is_some() {
            continue;
        }
        let reply = text_at(&m, "text")?;
        if !reply.trimmed().is_empty() {
            let key = there(&m, "at")?.map_or_else(|| Ok("None".into()), |a| string(&a))?;
            let words = say!("Haskap said: ", first(&reply, CHARS));
            out.push((say!("msg:", key), JOIN, words, reply, false));
        }
        break;
    }
    let now = version(doc)?;
    if now > before.1 {
        // A change Haskap made to the plan lands in the area of each agent it is about.
        let mut changed = vec![];
        for (n, step) in plan_text(doc.py(), doc.get_item("plan")?)? {
            if !before
                .0
                .get_item(n)?
                .is_some_and(|was| was.eq(&step).unwrap_or(false))
            {
                changed.push(string(&step)?);
            }
        }
        let changed = join(" ", &changed);
        if !changed.is_empty() {
            let words = say!("Haskap changed the plan: ", first(&changed, CHARS));
            out.push((
                say!("plan:v", now.to_string()),
                EVENT,
                words,
                changed,
                false,
            ));
        }
    }
    Ok(out)
}

// Returns: The agents Haskap asked in its last turn: (id, why) of those it invited, then of those here it @mentioned
//   in its reply to the person's last message; in ``doc`` they are asked now, and not again.
#[pyfunction]
fn haskap_asked(doc: &Dict<'_>) -> PyResult<Vec<(Text, Text)>> {
    let mut out = vec![];
    for invite in dicts(doc.get_item("invites")?)? {
        out.push((word(&invite, "guest")?, text_at(&invite, "why")?));
    }
    doc.set_item("invites", pyo3::types::PyList::empty(doc.py()))?;
    for m in items_at(doc, "messages")?.into_iter().rev() {
        let m = dict_of(m)?;
        if has(&m, "who", "person")? {
            break;
        }
        if !has(&m, "who", "planner")? || some(&m, "asked_agents")?.is_some() {
            continue;
        }
        m.set_item("asked_agents", true)?;
        let said = text_at(&m, "text")?;
        for row in mentioned(doc, said.clone().into_pyobject(doc.py())?.as_any())? {
            let id = word(&row, "id")?;
            if !out.iter().any(|(a, _)| *a == id) {
                out.push((id, first(&said, CHARS)));
            }
        }
        break;
    }
    Ok(out)
}

// Returns: Whether one more agent may not be offered or join now, whatever landed: the chat is in the middle of
//   setting something up, or since ``since`` an agent came or was offered, or Haskap's turn failed.
#[pyfunction]
fn one_came(doc: &Dict<'_>, since: f64) -> PyResult<bool> {
    if some(doc, "intent")?.is_some() {
        return Ok(true);
    }
    if since <= 0.0 {
        return Ok(false);
    }
    for (rows, key) in [("guests", "invited_at"), ("suggestions", "at")] {
        for row in dicts(doc.get_item(rows)?)? {
            if at(&row, key)? >= since {
                return Ok(true);
            }
        }
    }
    for m in dicts(doc.get_item("messages")?)? {
        if some(&m, "stop")?.is_some() && at(&m, "at")? >= since {
            return Ok(true);
        }
    }
    Ok(false)
}

// ----------------------------------------------------------------- a run's steps

// A step of a run that finished: its place in the graph, its entry, and how it ended.
type Finished = (Text, Text, Text);

// Returns: The steps of the run in ``folder`` that finished, from its audit records, in the order they finished; none
//   for a record that cannot be read.
fn finished(py: Python<'_>, folder: PathBuf) -> PyResult<Vec<Finished>> {
    const EVENT: &str = "adapter_finished";
    let path = folder.join("audit.jsonl");
    let lines = rows::of(py, &path, MAX_ARTIFACT, &[EVENT]);
    let read = lines.and_then(|mut lines| {
        lines.pop(); // (What is written of the next line.)
        let each = lines.iter().map(|l| match val::loaded(l.as_bytes()) {
            Ok(Some(row @ Val::Dict(_))) => Some(row),
            _ => None,
        });
        each.collect::<Option<Vec<_>>>()
    });
    let mut out = vec![];
    if let Some(rows) = read {
        let text = |row: &Val, key: &str| match row.get(key).filter(|v| v.truthy()) {
            Some(v) => string(v.into_pyobject(py)?.as_any()),
            None => Ok(Text::default()),
        };
        for r in &rows {
            let state = text(r, "state")?;
            let node = if state.is_empty() {
                text(r, "node")?
            } else {
                state
            };
            out.push((node, text(r, "entry_id")?, text(r, "status")?));
        }
        return Ok(out);
    }
    let path = path.into_pyobject(py)?;
    let read = crate::data::call(py, "harness.record.jsonl", "read_steps", (path,));
    let Some(all) = quiet(py, read)? else {
        return Ok(out);
    };
    for r in crate::data::items(&all)? {
        let Some(r) = as_dict(&r) else {
            continue;
        };
        if has(&r, "event", EVENT)? {
            let state = text_at(&r, "state")?;
            let node = if state.is_empty() {
                text_at(&r, "node")?
            } else {
                state
            };
            out.push((node, text_at(&r, "entry_id")?, text_at(&r, "status")?));
        }
    }
    Ok(out)
}

#[pyfunction]
fn finished_steps(py: Python<'_>, folder: PathBuf) -> PyResult<Vec<Dict<'_>>> {
    let all = finished(py, folder)?.into_iter();
    all.map(|(node, entry, status)| {
        Ok(dict!(py, {"node" => node, "entry" => entry, "status" => status}))
    })
    .collect()
}

// Returns: The number of the plan's step the graph's ``node`` stands for ("s3-superpowers" is step 3), as written.
fn step_of(node: &Text) -> Option<&str> {
    let all = node.as_ref().strip_prefix(b"s")?;
    let long = all.iter().take_while(|b| b.is_ascii_digit()).count();
    let number = all
        .get(..long)
        .filter(|n| !n.is_empty() && all.get(long) == Some(&b'-'))?;
    std::str::from_utf8(number).ok()
}

// Returns: The steps of the run in ``folder`` of ``doc``'s plan that finished and are not in ``doc`` as seen: (the
//   event's key, what happened in words). ``name`` says an entry's name.
#[pyfunction]
fn new_steps(doc: &Dict<'_>, folder: PathBuf, name: &Any<'_>) -> PyResult<Vec<(Text, Text)>> {
    let py = doc.py();
    let seen: HashSet<Text> = words(&dict_at(doc, "floor")?, "steps_seen")?
        .into_iter()
        .collect();
    let run = folder
        .file_name()
        .map(|n| n.to_os_string())
        .unwrap_or_default();
    let run: Text = run.into_pyobject(py)?.extract()?;
    let mut does = HashMap::new();
    for step in items_at(doc, "plan")? {
        if let Some(step) = as_dict(&step) {
            let n = some(&step, "n")?.map_or(Ok(0), |n| count(&n))?;
            does.insert(n, text_at(&step, "does")?);
        }
    }
    let mut out = vec![];
    for (node, entry, status) in finished(py, folder)? {
        let key = say!("step:", run, ":", node);
        if node.is_empty() || seen.contains(&key) {
            continue;
        }
        let step = step_of(&node);
        let entry = string(&name.call1((entry,))?)?;
        let mut said = say!(
            entry,
            " finished step ",
            step.map_or(node.clone(), Text::from)
        );
        if !status.is_empty() {
            said.push(say!(" (", status, ")"));
        }
        let does = step.and_then(|n| does.get(&n.parse::<i64>().ok()?));
        if let Some(does) = does.filter(|d| !d.is_empty()) {
            said.push(say!(": ", does));
        }
        out.push((key, said));
    }
    Ok(out)
}

// What harness/haskap_agents/groupchat.py calls.
#[pymodule(name = "group_round")]
pub mod part {
    #[pymodule_export]
    use super::{
        asked, finished_steps, floor_words, going, haskap_asked, landed, mentioned, new_steps,
        one_came, plan_before, plan_text, round_text, to_everyone, wave,
    };
    #[pymodule_export]
    const MESSAGES: usize = super::MESSAGES;
}
