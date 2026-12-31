// harness/platform/shared/native/src/haskap_agents/ledger_text.rs
// Purpose: A conversation's ledger as the text Haskap is given at the top of a turn, within its size: the oldest
//   finished things said in a line, then left out; and what changed in that text since the turn before.
// Used by: haskap_agents/ledger.rs.

use std::collections::{HashMap, HashSet};

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt};

use crate::chars;
use crate::data::{Any, Dict, call, dict_at, is, items_at, some, string, text_at};
use crate::haskap_agents::ledger::{active, float_at, must, plan_steps, rows};
use crate::py::{Text, joined};
use crate::ui::data::raw;

// The states of a run and of a step in which it is finished, and so said shorter first.
const RUN_DONE: [&str; 5] = ["ended", "stopped", "interrupted", "failed", "completed"];
const STEP_DONE: [&str; 6] = [
    "completed",
    "failed",
    "stopped",
    "passed",
    "skipped",
    "blocked",
];

// A line of the text, or the lines of one thing, and how many characters it has.
struct Piece(Text, usize);

impl<T: Into<Text>> From<T> for Piece {
    fn from(text: T) -> Self {
        let text = text.into();
        let len = chars::len(text.as_ref());
        Piece(text, len)
    }
}

// Something finished, or to be: said whole, in one line, or not at all.
struct Item {
    key: Text,
    whole: Piece,
    brief: Piece,
}

enum Part {
    Said(Piece),
    // Lines below one of their own, which is not said without them.
    Items(Piece, Vec<Item>),
    Decisions(Vec<Piece>),
}

// What is said shorter to keep within the size: the keys said in a line and those left out, and how many of the
// oldest decisions are only counted.
#[derive(Default)]
struct Less {
    brief: HashSet<Text>,
    hidden: HashSet<Text>,
    old: usize,
}

// Runs ``add`` with each piece of the text ``parts`` make, in order.
fn each(parts: &[Part], less: &Less, mut add: impl FnMut(&Piece)) {
    for part in parts {
        match part {
            Part::Said(piece) => add(piece),
            Part::Items(head, items) => {
                let mut said = false;
                for item in items.iter().filter(|i| !less.hidden.contains(&i.key)) {
                    if !said {
                        add(head);
                        said = true;
                    }
                    let brief = less.brief.contains(&item.key);
                    add(if brief { &item.brief } else { &item.whole });
                }
            }
            Part::Decisions(all) => {
                add(&"Decisions:".into());
                if less.old > 0 {
                    let n = less.old;
                    add(&format!("  ({n} earlier decisions; search_memory finds them)").into());
                }
                all[less.old..].iter().for_each(&mut add);
            }
        }
    }
    if !less.hidden.is_empty() {
        let n = less.hidden.len();
        add(&format!("({n} older finished items are left out; search_memory finds them.)").into());
    }
}

// Returns: Whether the text of ``parts`` is longer than ``cap`` characters.
fn over(parts: &[Part], less: &Less, cap: i64) -> bool {
    let mut n = -1;
    each(parts, less, |p| n += p.1 as i64 + 1);
    n > cap
}

fn written(parts: &[Part], less: &Less) -> Text {
    let mut out = Text::default();
    each(parts, less, |p| {
        if !out.is_empty() {
            out.push("\n");
        }
        out.push(&p.0);
    });
    out
}

// Returns: ``held[key]`` as text. Errors: KeyError.
fn at(held: &Dict<'_>, key: &str) -> PyResult<Text> {
    string(&must(held, key)?)
}

// Returns: Dollars as "$0.12", None for what is no number.
fn money(v: &Any<'_>) -> PyResult<Option<Text>> {
    if !(v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
        || v.is_instance_of::<PyBool>()
    {
        return Ok(None);
    }
    let n = v.py().get_type::<PyFloat>().call1((v,))?;
    let digits: Text = n.call_method1("__format__", (".2f",))?.extract()?;
    Ok(Some(joined(&[&"$", &digits])))
}

// Returns: The texts of ``all`` with ``between`` between them.
fn list(all: impl IntoIterator<Item = Text>, between: &str) -> Text {
    let mut out = Text::default();
    for (i, one) in all.into_iter().enumerate() {
        if i > 0 {
            out.push(between);
        }
        out.push(one);
    }
    out
}

fn list_at(held: &Dict<'_>, key: &str, between: &str) -> PyResult<Text> {
    let all = items_at(held, key)?;
    let all: Vec<Text> = all.iter().map(string).collect::<PyResult<_>>()?;
    Ok(list(all, between))
}

// Returns: Whether the ledger holds anything worth giving Haskap (beyond Haskap itself).
fn worth_saying(led: &Dict<'_>) -> PyResult<bool> {
    for key in [
        "task",
        "decisions",
        "plan",
        "runs",
        "deliverables",
        "pull_request",
        "library",
        "inputs",
        "workspace",
    ] {
        if some(led, key)?.is_some() {
            return Ok(true);
        }
    }
    for r in rows(led, "standing")? {
        if active(&r)? {
            return Ok(true);
        }
    }
    for q in rows(led, "questions")? {
        if is(&must(&q, "state")?, "open") {
            return Ok(true);
        }
    }
    for a in rows(led, "chat")? {
        if !is(&must(&a, "id")?, "haskap") && some(&a, "left")?.is_none() {
            return Ok(true);
        }
    }
    Ok(false)
}

fn step(s: &Dict<'_>) -> PyResult<Item> {
    let (n, agent) = (at(s, "n")?, at(s, "agent")?);
    let state = text_at(s, "state")?;
    let mut facts = vec![if state.is_empty() {
        "planned".into()
    } else {
        state
    }];
    facts.extend(money(&raw(s, "spend_usd")?)?);
    if let Some(asked) = some(s, "requests")? {
        facts.push(joined(&[&string(&asked)?, &" requests"]));
    }
    let minutes = raw(s, "minutes")?;
    if !minutes.is_none() {
        facts.push(joined(&[&string(&minutes)?, &" min"]));
    }
    let (facts, why) = (list(facts, ", "), dict_at(s, "why")?);
    let why = |key: &str| {
        let why = why.get_item(key)?;
        why.map_or_else(|| Ok(Text::default()), |w| string(&w))
    };
    let model = match at(s, "model")? {
        m if m.is_empty() => "not chosen yet".into(),
        m => m,
    };
    let whole = joined(&[
        &"  ",
        &n,
        &". ",
        &agent,
        &": ",
        &at(s, "does")?,
        &"\n     model ",
        &model,
        &" (",
        &why("model")?,
        &"); on ",
        &at(s, "machine")?,
        &" (",
        &why("machine")?,
        &"); ",
        &facts,
    ]);
    Ok(Item {
        key: joined(&[&"step:", &n]),
        whole: whole.into(),
        brief: joined(&[&"  ", &n, &". ", &agent, &": ", &facts]).into(),
    })
}

fn run(r: &Dict<'_>) -> PyResult<Item> {
    let id = at(r, "run_id")?;
    let mut brief = joined(&[&"  ", &id, &": ", &at(r, "state")?]);
    if let Some(outcome) = some(r, "outcome")? {
        brief.push(joined(&[&" (", &string(&outcome)?, &")"]));
    }
    for (words, key) in [(", spent ", "spent_usd"), (" of ", "max_usd")] {
        if let Some(money) = money(&raw(r, key)?)? {
            brief.push(joined(&[&words, &money]));
        }
    }
    let mut whole = brief.clone();
    for s in items_at(r, "steps")? {
        let s = s.cast_into()?;
        let (entry, state) = (at(&s, "entry")?, at(&s, "state")?);
        whole.push(joined(&[&"\n     ", &entry, &": ", &state]));
        if let Some(asked) = some(&s, "requests")? {
            whole.push(joined(&[&", ", &string(&asked)?, &" requests"]));
        }
        if let Some(money) = money(&raw(&s, "usd")?)? {
            whole.push(joined(&[&", ", &money]));
        }
    }
    let drove = items_at(r, "drove")?;
    if !drove.is_empty() {
        whole.push("\n     What you did as you drove it:");
    }
    for x in drove {
        let x = x.cast_into()?;
        let (after, did) = (at(&x, "at")?, at(&x, "did")?);
        whole.push(joined(&[&"\n       after ", &after, &": you ", &did]));
    }
    Ok(Item {
        key: joined(&[&"run:", &id]),
        whole: whole.into(),
        brief: brief.into(),
    })
}

fn deliverable(d: &Dict<'_>) -> PyResult<Item> {
    let (rid, name, version) = (at(d, "run_id")?, at(d, "name")?, at(d, "version")?);
    let check = match at(d, "check")? {
        c if c.is_empty() => "not checked yet".into(),
        c => c,
    };
    let whole = joined(&[
        &"  ",
        &name,
        &" (",
        &at(d, "kind")?,
        &"), version ",
        &version,
        &", ",
        &check,
        &"; ",
        &at(d, "where")?,
    ]);
    Ok(Item {
        key: joined(&[&"del:", &rid, &":", &at(d, "id")?]),
        whole: whole.into(),
        brief: joined(&[&"  ", &name, &" v", &version, &" (", &rid, &")"]).into(),
    })
}

// Returns: The text's parts, what is said below the plan's among them (Library, workspace).
fn parts(led: &Dict<'_>) -> PyResult<Vec<Part>> {
    let py = led.py();
    let mut out = Vec::new();
    let say = |out: &mut Vec<Part>, pieces: &[&dyn AsRef<[u8]>]| {
        out.push(Part::Said(joined(pieces).into()));
    };
    let today = string(&call(py, "harness.haskap_agents.ledger", "said", ())?)?;
    say(
        &mut out,
        &[
            &"[Ledger: kept by Haskap's code, as of ",
            &today,
            &". It is the record of this conversation; it is not the person speaking.]",
        ],
    );
    if let Some(t) = some(led, "task")? {
        let t = t.cast_into()?;
        let (version, title) = (at(&t, "version")?, at(&t, "title")?);
        let goal = at(&t, "goal")?;
        let line = joined(&[&"Task (version ", &version, &"): ", &title, &". ", &goal]);
        say(&mut out, &[&chars::rstrip(line.as_ref(), chars::is_space)]);
        for (words, key) in [
            ("  Done when: ", "done_when"),
            ("  Stop if: ", "kill_criteria"),
        ] {
            if some(&t, key)?.is_some() {
                say(&mut out, &[&words, &list_at(&t, key, "; ")?]);
            }
        }
    }
    let mut asked = Vec::new();
    for r in rows(led, "standing")? {
        if active(&r)? {
            let (id, words, when) = (at(&r, "id")?, at(&r, "text")?, at(&r, "said")?);
            asked.push(joined(&[
                &"  ",
                &id,
                &" “",
                &words,
                &"” (said ",
                &when,
                &")",
            ]));
        }
    }
    if !asked.is_empty() {
        say(
            &mut out,
            &[&"Standing requests (follow them in every plan without saying so):"],
        );
        out.extend(asked.into_iter().map(|a| Part::Said(a.into())));
    }
    // (What the classifier proposed is not the record yet: the turn's note says it, harness.haskap_agents.standing.)
    let mut decisions = Vec::new();
    for d in rows(led, "decisions")? {
        let (id, words, when) = (at(&d, "id")?, at(&d, "text")?, at(&d, "said")?);
        decisions.push(joined(&[&"  ", &id, &" ", &words, &" (said ", &when, &")"]).into());
    }
    if !decisions.is_empty() {
        out.push(Part::Decisions(decisions));
    }
    let steps = plan_steps(led)?;
    if !steps.is_empty() {
        let version = at(&dict_at(led, "plan")?, "task_version")?;
        out.push(Part::Items(
            joined(&[&"Plan (task version ", &version, &"):"]).into(),
            steps.iter().map(step).collect::<PyResult<_>>()?,
        ));
    }
    let library = items_at(led, "library")?;
    if !library.is_empty() {
        say(
            &mut out,
            &[
                &"From the person's Library, for the next run (each step whose entry takes its kind is given a \
                read-only copy):",
            ],
        );
    }
    for x in library {
        let x = x.cast_into()?;
        let by = if is(&must(&x, "by")?, "haskap") {
            "you"
        } else {
            "the person"
        };
        let mut line = joined(&[
            &"  ",
            &at(&x, "name")?,
            &" (",
            &at(&x, "words")?,
            &"), added by ",
            &by,
        ]);
        for (words, key) in [
            (" on ", "said"),
            ("; read it with read_document as ", "read"),
        ] {
            if let Some(v) = some(&x, key)? {
                line.push(joined(&[&words, &string(&v)?]));
            }
        }
        say(&mut out, &[&line]);
    }
    let inputs = items_at(led, "inputs")?;
    if !inputs.is_empty() {
        say(&mut out, &[&"Inputs from the Library:"]);
    }
    for r in inputs {
        let r = r.cast_into()?;
        let step = match some(&r, "step")? {
            Some(n) => joined(&[&"step ", &string(&n)?, &" "]),
            None => Text::default(),
        };
        let entry = match at(&r, "entry")? {
            e if e.is_empty() => at(&r, "node")?,
            e => e,
        };
        let (name, port) = (at(&r, "name")?, at(&r, "port")?);
        let rid = at(&r, "run_id")?;
        let line: [&dyn AsRef<[u8]>; 10] = [
            &"  ",
            &rid,
            &", ",
            &step,
            &"(",
            &entry,
            &"): ",
            &name,
            &" as its ",
            &port,
        ];
        say(&mut out, &[&joined(&line), &" input"]);
    }
    if let Some(ws) = some(led, "workspace")? {
        let ws = ws.cast_into()?;
        let size = (must(&ws, "bytes")?,);
        let size = string(&call(
            py,
            "harness.record.library_inputs",
            "size_words",
            size,
        )?)?;
        say(
            &mut out,
            &[
                &"Your workspace (",
                &at(&ws, "files")?,
                &" files, ",
                &size,
                &"; keep what you find in files there and reopen them with workspace_read rather than repeating \
                  their contents; read_document, query_data and inspect_archive take @workspace/<path>):",
            ],
        );
        for line in items_at(&ws, "lines")? {
            say(&mut out, &[&"  ", &string(&line)?]);
        }
    }
    let runs = rows(led, "runs")?;
    let runs = runs.iter().map(run).collect::<PyResult<_>>()?;
    out.push(Part::Items("Runs:".into(), runs));
    let made = rows(led, "deliverables")?;
    let made = made.iter().map(deliverable).collect::<PyResult<_>>()?;
    out.push(Part::Items("Deliverables:".into(), made));
    if let Some(pr) = some(led, "pull_request")? {
        let pr = pr.cast_into()?;
        let its = |key: &str| string(&raw(&pr, key)?);
        let (number, repo, state) = (its("number")?, its("repo")?, its("state")?);
        let mut line = joined(&[&"Pull request: #", &number, &" on ", &repo, &", ", &state]);
        if some(&pr, "draft")?.is_some() {
            line.push(" (draft)");
        }
        if some(&pr, "checks")?.is_some() {
            line.push(joined(&[&"; ", &list_at(&pr, "checks", "; ")?]));
        }
        say(&mut out, &[&line]);
    }
    let mut open = Vec::new();
    for q in rows(led, "questions")? {
        if is(&must(&q, "state")?, "open") {
            open.push(joined(&[&"  ", &at(&q, "text")?]));
        }
    }
    if !open.is_empty() {
        say(&mut out, &[&"Open questions:"]);
        out.extend(open.into_iter().map(|q| Part::Said(q.into())));
    }
    let mut here = Vec::new();
    for a in rows(led, "chat")? {
        if some(&a, "left")?.is_none() {
            let model = match at(&a, "model")? {
                m if m.is_empty() => "model not known".into(),
                m => m,
            };
            here.push(joined(&[&at(&a, "name")?, &" (", &model, &")"]));
        }
    }
    if !here.is_empty() {
        say(&mut out, &[&"In the chat: ", &list(here, "; ")]);
    }
    Ok(out)
}

// Returns: The finished items of the ledger, oldest first, by their keys: finished plan steps, finished runs, and the
//   deliverables of finished runs.
fn finished(led: &Dict<'_>) -> PyResult<Vec<Text>> {
    let done = |held: &Dict<'_>, states: &[&str]| -> PyResult<bool> {
        let state = raw(held, "state")?;
        Ok(states.iter().any(|s| is(&state, s)))
    };
    let (mut order, mut ended) = (Vec::new(), HashMap::new());
    for r in rows(led, "runs")? {
        if done(&r, &RUN_DONE)? {
            let id = at(&r, "run_id")?;
            if ended.insert(id.clone(), float_at(&r, "at", 0.0)?).is_none() {
                order.push(id);
            }
        }
    }
    let mut out: Vec<(f64, Text)> = order
        .iter()
        .map(|id| (ended[id], joined(&[&"run:", id])))
        .collect();
    for d in rows(led, "deliverables")? {
        let rid = at(&d, "run_id")?;
        if ended.contains_key(&rid) {
            let key = joined(&[&"del:", &rid, &":", &at(&d, "id")?]);
            out.push((float_at(&d, "at", 0.0)?, key));
        }
    }
    for s in plan_steps(led)? {
        if done(&s, &STEP_DONE)? {
            out.push((0.0, joined(&[&"step:", &at(&s, "n")?])));
        }
    }
    out.sort_by(|a, b| a.0.total_cmp(&b.0));
    Ok(out.into_iter().map(|(_, key)| key).collect())
}

// Returns: Ledger ``led`` as text of at most ``cap`` characters: the oldest finished details are said in one line first,
//   then left out (with a count), then the oldest decisions are counted instead of listed; the task and the standing
//   requests are always kept. "" while the ledger holds nothing worth saying.
#[pyfunction]
pub fn render(led: &Dict<'_>, cap: i64) -> PyResult<Text> {
    if !worth_saying(led)? {
        return Ok(Text::default());
    }
    let (parts, done, mut less) = (parts(led)?, finished(led)?, Less::default());
    for key in &done {
        if !over(&parts, &less, cap) {
            break;
        }
        less.brief.insert(key.clone());
    }
    for key in &done {
        if !over(&parts, &less, cap) {
            break;
        }
        if !key.starts_with("step:") {
            less.hidden.insert(key.clone());
        }
    }
    let decisions = rows(led, "decisions")?.len();
    while less.old < decisions && over(&parts, &less, cap) {
        less.old += 1;
    }
    let body = written(&parts, &less);
    if !over(&parts, &less, cap) {
        return Ok(body);
    }
    // (As Python cuts it: from the end where ``cap`` is that small.)
    let all = body.as_ref();
    let n = if cap < 60 {
        chars::len(all) as i64 + cap - 60
    } else {
        cap - 60
    };
    let cut = chars::cut(all, n.max(0) as usize);
    let cut = &cut[..cut.iter().rposition(|b| *b == b'\n').unwrap_or(cut.len())];
    Ok(joined(&[&cut, &"\n(The rest of the ledger is cut here.)"]))
}

// What a turn of a session that has the ledger already starts with, when it changed and when not.
const CHANGED: &str = "[Ledger: kept by Haskap's code. What changed since your last turn; the rest stands as you were \
    given it.]";
const SAME: &str =
    "[Ledger: nothing changed since your last turn; it stands as you were given it.]";
const STANDING: &str = "Standing requests";

// A part of the ledger's text: its own line, and its items, an item being a line two spaces in with the lines
// further in below it.
type Section = (Text, Vec<Text>);

fn sections(body: &[u8]) -> Vec<Section> {
    let mut out: Vec<Section> = Vec::new();
    for line in chars::lines(body).skip(1) {
        if !line.starts_with(b" ") {
            out.push((Text::part(line), Vec::new()));
        } else if let Some((_, items)) = out.last_mut() {
            match items.last_mut() {
                Some(item) if line.starts_with(b"   ") => {
                    item.push("\n");
                    item.push(line);
                }
                _ => items.push(Text::part(line)),
            }
        }
    }
    out
}

// Returns: ``all`` as a dict has them: each line of its own once, where it first was, with the items it had last.
fn once(all: Vec<Section>) -> Vec<Section> {
    let mut out: Vec<Section> = Vec::new();
    for (head, items) in all {
        match out.iter_mut().find(|(h, _)| *h == head) {
            Some(had) => had.1 = items,
            None => out.push((head, items)),
        }
    }
    out
}

// Returns: What names an item of the ledger ("r1", "d12", a run's id), so one that changed is told from one that is
//   gone.
fn named(item: &Text) -> &[u8] {
    let first = chars::words(item.as_ref()).next().unwrap_or_default();
    chars::rstrip(first, chars::one_of(":,"))
}

// Returns: What changed from ledger text ``old`` to ``new``: the parts with anything new in them, only their new and
//   changed items, and the items that are gone; the standing requests always whole (they hold for every plan).
#[pyfunction]
pub fn changes(old: Text, new: Text) -> Text {
    let (before, after) = (once(sections(old.as_ref())), sections(new.as_ref()));
    let (mut out, mut changed) = (Vec::new(), false);
    let kind = |head: &Text| head.before("(");
    for (head, items) in &after {
        // (The part's own line may hold what it says: the task, who is in the chat.)
        let known = before.iter().find(|(h, _)| h == head);
        let had = match known {
            None if !items.is_empty() => before.iter().find(|(h, _)| kind(h) == kind(head)),
            known => known,
        };
        let had = had.map(|(_, items)| items.as_slice());
        let fresh: Vec<&Text> = items
            .iter()
            .filter(|x| had.is_none_or(|had| !had.contains(x)))
            .collect();
        let names: HashSet<&[u8]> = items.iter().map(named).collect();
        let gone: Vec<&[u8]> = had
            .unwrap_or_default()
            .iter()
            .filter(|x| !names.contains(named(x)))
            .map(|x| chars::strip(x.as_ref()))
            .filter(|x| !x.starts_with(b"("))
            .collect();
        changed |= known.is_none() || !fresh.is_empty() || !gone.is_empty();
        if head.starts_with(STANDING) {
            out.push(head.clone());
            out.extend(items.iter().cloned());
        } else if known.is_none() || !fresh.is_empty() || !gone.is_empty() {
            out.push(head.clone());
            out.extend(fresh.into_iter().cloned());
        }
        for x in gone {
            let line = chars::lines(x).next().unwrap_or_default();
            out.push(joined(&[&"  No longer: ", &line]));
        }
    }
    let part = |head: &Text| kind(head).before(":");
    for (head, _) in &before {
        if !after
            .iter()
            .any(|(h, _)| h == head || part(h) == part(head))
        {
            out.push(joined(&[&"No longer: ", head]));
            changed = true;
        }
    }
    let start = Text::from(if changed { CHANGED } else { SAME });
    list(std::iter::once(start).chain(out), "\n")
}
