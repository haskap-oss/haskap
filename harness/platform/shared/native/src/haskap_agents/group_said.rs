// harness/platform/shared/native/src/haskap_agents/group_said.rs
// Purpose: What is said in the group chat's turns: what an agent is told before it speaks, what its answer (or its
//   failure) is kept as, the question it asks the person, and what Haskap is asked to do with the agents' points.
// Used by: harness/haskap_agents/groupchat.py, which runs the turns; harness/voice/call.py; group_round.rs.

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList};

use super::floor;
use super::say::{count, dict_of, dicts, first, join, say, there, words};
use crate::chars;
use crate::data::{
    Any, Dict, as_dict, call, dict, dict_at, is_bool, items_at, some, string, text_at, text_if,
};
use crate::py::Text;
use crate::pyre::{Halves, Lazy, Re};

// What an agent that may stay quiet answers to say nothing: its turn then leaves no message and no card, as a person
// who has nothing to add says nothing.
pub const PASS: &str = "PASS";
// What an agent's brief calls the words it answers when the person did not name it.
pub const JOIN: &str = "You were not asked by name: this is about your area, so you may join in once. Add only what is \
    new for your area, in a few sentences. If you have nothing worth adding, answer only PASS: nothing is shown.";
const CARRIED: &str =
    "The person spoke while you were answering, so you stopped. Answer their new message instead:";
pub const EVENT: &str = "Something happened in your area. You may join in once: add only what is new for your area, in a \
    few sentences. If you have nothing worth adding, answer only PASS: nothing is shown.";
// What an agent is told, in Full auto, when the others said something since it last spoke: it speaks only when it adds
// something, as in a real group, and may stay quiet.
const DISCUSS: &str = "The agents here are talking it over. Below is what was said in this round. Speak only if you add \
    something from your own role and skill: you disagree, see a mistake, can answer a question put to you, or can \
    build on a point with something new. Leave what is outside your role to the agent whose it is. Do not repeat a \
    point someone already made, agree for its own sake or sum up. When what you would say rests on a fact you are \
    not sure of (a law, a standard, how a browser, library or service behaves today), do not guess: check it on the \
    web if you can, else say plainly that it is unchecked. Say it in a few sentences, to whoever it is for \
    (\"@reviewer, ...\"). If you have nothing worth adding, answer only PASS: nothing is shown, and you can still \
    speak later if something new comes up.";
// An agent of the person's own answers, and gives no verdict.
const AGENT: &str = "agent";
// The longest area taken from a saved agent's description.
const AREA_CHARS: usize = 80;
// The most answers to choose from in a question of an agent's.
const OPTIONS: usize = 4;

// "/invite <agent>" and "/dismiss <agent>".
static COMMAND: Lazy = Lazy::new(|| Re::new(r"^/(invite|dismiss)\s+@?(\S.*)$", "i"));
// An agent asking for the person's attention in what it said.
static YOU: Lazy = Lazy::new(|| Re::new(r"(?<![\w@])@you(?![\w-])", "i"));

// Returns: What ``text`` tells the chat to do: ("invite" or "dismiss", the agent's name), None for a message.
#[pyfunction]
fn command<'py>(text: &Any<'py>) -> PyResult<Option<(String, Any<'py>)>> {
    let (halves, [text_]) = Halves::of([text])?;
    if !text_.starts_with('/') {
        return Ok(None);
    }
    let Some(m) = COMMAND.search(&text_) else {
        return Ok(None);
    };
    let name = halves.back(text.py(), m.text(2))?;
    Ok(Some((m.text(1).to_ascii_lowercase(), name)))
}

// Returns: An agent's area in a few words: ``area``, a built-in one's own, else the first sentence or clause of what
//   it ``does`` (its owner's words), at most AREA_CHARS.
#[pyfunction]
fn area_of(area: Text, does: &Any<'_>) -> PyResult<Text> {
    if !area.is_empty() {
        return Ok(area);
    }
    let text = crate::data::text(does)?.squeezed();
    let text = text.as_ref();
    let ends = text
        .windows(2)
        .position(|w| b".:;!?".contains(&w[0]) && w[1] == b' ');
    let one = chars::rstrip(ends.map_or(text, |i| &text[..=i]), chars::one_of(".:;!? "));
    let short = chars::cut(one, AREA_CHARS);
    if short.len() == one.len() {
        return Ok(Text::part(one));
    }
    let word = memchr::memrchr(b' ', short).map_or(short, |i| &short[..i]);
    Ok(Text::part(word))
}

// ----------------------------------------------------------------- what it is shown

// Returns: The answers offered with question ``q``, or the questions of survey ``s``, each made by ``each``.
fn made<'py>(
    held: &Dict<'py>,
    key: &str,
    each: impl Fn(Dict<'py>) -> PyResult<Any<'py>>,
) -> PyResult<Bound<'py, PyList>> {
    let all: Vec<_> = dicts(held.get_item(key)?)?
        .into_iter()
        .map(each)
        .collect::<PyResult<_>>()?;
    PyList::new(held.py(), all)
}

// Returns: ``held.get(key) or []``.
fn listed<'py>(held: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    Ok(some(held, key)?.unwrap_or_else(|| PyList::empty(held.py()).into_any()))
}

// Returns: What an agent sees of ``doc``: its task, plan and alternatives, or, before there is a plan, the request,
//   Haskap's questions and the last of what was said.
fn seen<'py>(doc: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = doc.py();
    let none = || py.None().into_bound(py);
    if let Some(task) = some(doc, "task")? {
        let plan = PyList::empty(py);
        for step in items_at(doc, "plan")? {
            // (Which facts a step was given is the planner's.)
            match as_dict(&step) {
                Some(step) if step.contains("memory")? => {
                    let step = step.copy()?;
                    step.del_item("memory")?;
                    plan.append(step)?;
                }
                _ => plan.append(step)?,
            }
        }
        let others = listed(doc, "alternatives")?;
        return Ok(dict!(py, {"task" => task, "plan" => plan, "alternatives" => others}));
    }
    let option = |o: Dict<'py>| super::say::at(&o, "label");
    let question = |q: Dict<'py>| {
        let options = made(&q, "options", option)?;
        let q = super::say::at(&q, "question")?;
        Ok(dict!(py, {"question" => q, "options" => options}).into_any())
    };
    let questions = PyList::empty(py);
    for survey in dicts(doc.get_item("surveys")?)? {
        for q in made(&survey, "questions", question)? {
            questions.append(q)?;
        }
    }
    let said = PyList::empty(py);
    let messages = items_at(doc, "messages")?;
    for m in &messages[messages.len().saturating_sub(6)..] {
        let m = dict_of(m.clone())?;
        let who = m.get_item("who")?.unwrap_or_else(none);
        let counts = ["person", "planner", "haskap"].iter();
        if counts.into_iter().any(|w| crate::data::is(&who, w)) {
            said.append(dict!(py, {"who" => who, "text" => first(&text_at(&m, "text")?, 1500)}))?;
        }
    }
    let request = doc
        .get_item("request")?
        .unwrap_or_else(|| "".into_pyobject(py).unwrap().into_any());
    Ok(dict!(py, {"request" => request, "questions" => questions, "said" => said}))
}

// Returns: What Haskap verified about the project ``doc`` uses, for an agent asked ``text``; "" without one, or where
//   the conversation uses no memory.
fn facts(doc: &Dict<'_>, text: &Text) -> PyResult<Text> {
    let py = doc.py();
    let project = doc.get_item("project")?.and_then(|p| as_dict(&p));
    let path = project.map(|p| some(&p, "path")).transpose()?.flatten();
    let off = doc.get_item("memory")?.is_some_and(|m| is_bool(&m, false));
    let Some(path) = path.filter(|_| !off) else {
        return Ok(Text::default());
    };
    let task = some(doc, "task")?.unwrap_or_else(|| PyDict::new(py).into_any());
    let task: Text = crate::py::dumps(&task)?.extract()?;
    call(
        py,
        "harness.memory",
        "for_guests",
        (path, say!(task, "\n", text)),
    )?
    .extract()
}

// Returns: What an agent is shown in a turn (harness.haskap_agents.groupchat.brief): ``group`` what its brief says of the
//   others here ("" for none), ``team`` whether it works with them, ``label`` what ``text`` is.
#[pyfunction]
fn brief(doc: &Dict<'_>, text: Text, label: Text, group: Text, team: bool) -> PyResult<Text> {
    let py = doc.py();
    let how = dict!(py, {"indent" => 1});
    let json = py.import("json")?.getattr("dumps")?;
    let json: Text = json.call((seen(doc)?,), Some(&how))?.extract()?;
    let mut out = say!("The task, its plan and the alternatives:\n", json);
    let facts = facts(doc, &text)?;
    for part in [facts, group] {
        if !part.is_empty() {
            out.push(say!("\n\n", part));
        }
    }
    if team {
        out.push(
            "\n\nYou work with the other agents here: to ask one of them something in its area, write @ and its \
             name in your reply (\"@reviewer, does the evidence hold?\"); it answers you. When the person must \
             decide something, ask them with your ask_you tool (one question, a few answers to choose from) rather \
             than writing @you. Do neither when it is not needed.",
        );
    }
    let label = if label.is_empty() {
        "The person asks you:".into()
    } else {
        label
    };
    out.push(say!("\n\n", label, "\n", text));
    Ok(out)
}

// ----------------------------------------------------------------- what it answers

// Returns: ``text`` in capitals without the space around it, as far as it may be PASS: None for one that is longer.
fn short(text: &Text) -> Option<String> {
    let bare = chars::strip(text.as_ref());
    // (No other text is PASS in capitals; one much longer is not looked at whole: it is asked as a reply is written.)
    let plain = bare.is_ascii() && bare.len() <= 64;
    plain.then(|| String::from_utf8_lossy(bare).to_ascii_uppercase())
}

// Returns: Whether an agent's reply ``text`` is PASS: it has nothing to add.
#[pyfunction]
fn passed(text: &Any<'_>) -> PyResult<bool> {
    let text = crate::data::text(text)?;
    let bare = chars::strip(text.as_ref());
    let mark = || chars::one_of(".*`\"'");
    let bare = chars::rstrip(chars::lstrip(bare, mark()), mark());
    Ok(bare.eq_ignore_ascii_case(PASS.as_bytes()))
}

// Returns: Whether the reply so far, ``text``, of an agent that may stay quiet may be shown: it is not PASS or its start.
#[pyfunction]
fn may_show(text: &Any<'_>) -> PyResult<bool> {
    let said = short(&crate::data::text(text)?);
    Ok(!said.is_some_and(|s| PASS.starts_with(&s)) && !passed(text)?)
}

// Returns: What give_verdict makes of ``a``: (the card's verdict, summary and points, what the agent is told, whether that
//   is an error). ``given`` says it already gave one.
#[pyfunction]
fn verdict<'py>(a: &Dict<'py>, given: bool) -> PyResult<(Option<Dict<'py>>, &'static str, bool)> {
    let py = a.py();
    let said = text_at(a, "verdict")?.trimmed().lower(py)?;
    let summary = text_at(a, "summary")?.trimmed();
    let points = words(a, "points")?.into_iter().map(|p| p.trimmed());
    let points: Vec<Text> = points.filter(|p| !p.is_empty()).take(5).collect();
    let known = ["agree", "concerns", "disagree"].iter().any(|v| said.is(v));
    if !known || summary.is_empty() {
        let why = "A verdict is agree, concerns or disagree, with a summary.";
        return Ok((None, why, true));
    }
    if given {
        return Ok((None, "You already gave your verdict.", true));
    }
    let card = dict!(py, {"verdict" => said, "summary" => summary, "points" => points});
    let told = "Recorded; it is shown to the person and given to Haskap.";
    Ok((Some(card), told, false))
}

// Returns: The stop of an agent's turn that ended at its plan's usage limit (``fail`` its failure, of
//   conversation.LIMIT_KINDS), in the words of the planner's own, "{name}" for the agent; None for another failure.
#[pyfunction]
fn limit_stop<'py>(
    connection: &Any<'py>,
    fail: &Dict<'py>,
    sent: bool,
    now: &Any<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = fail.py();
    let kinds = py
        .import("harness.haskap_agents.conversation")?
        .getattr("LIMIT_KINDS")?;
    if !kinds.contains(text_at(fail, "kind")?)? {
        return Ok(None);
    }
    let split = call(py, "harness.haskap_agents.hosting", "split", (connection,))?;
    let route = split.get_item(0)?;
    let adapter = call(py, "harness.providers", "adapter", (&route,))?;
    let name = if adapter.is_truthy()? {
        adapter.getattr("name")?
    } else {
        route.clone()
    };
    let plan = say!(
        if crate::data::is(&route, "kimi-code") {
            ""
        } else {
            "the "
        },
        string(&name)?
    );
    let reset = there(fail, "reset_at")?;
    let reset = reset.filter(|r| r.is_instance_of::<PyInt>() || r.is_instance_of::<PyFloat>());
    let mut recovery = if reset.is_some() {
        "Retry asks it again after the limit resets.".into()
    } else {
        let how = " did not say when it resets. Choose Try again when you are ready: it allows one attempt, then Retry.";
        say!(plan.first_letter(true), how)
    };
    if !sent {
        recovery.push(" Nothing was sent.");
    }
    let error = say!(
        "The {name} could not answer: ",
        plan,
        " has reached its usage limit."
    );
    let unknown = reset.is_none();
    Ok(Some(dict!(py, {
        "kind" => "plan_limit", "error" => error, "recovery" => recovery, "sent" => sent, "route" => route,
        "route_name" => name, "reset_at" => reset, "unknown_reset" => unknown, "at" => now,
    })))
}

// Returns: ``text`` with ``name`` for each "{name}" in it.
fn named(text: &Text, mark: &str, name: &Text) -> Text {
    Text::part(&chars::replace(
        text.as_ref(),
        mark.as_bytes(),
        name.as_ref(),
    ))
}

// Returns: The card of an agent that could not answer: ``r`` is what its session answered.
fn failed<'py>(
    (id, name, own): (&Text, &Text, bool),
    r: &Any<'py>,
    connection: &Any<'py>,
    now: &Any<'py>,
) -> PyResult<Dict<'py>> {
    let py = r.py();
    let got = as_dict(r);
    let failure = got
        .as_ref()
        .map(|r| some(r, "failure"))
        .transpose()?
        .flatten();
    let fail = match failure {
        None => PyDict::new(py),
        Some(f) => match as_dict(&f) {
            Some(f) => f,
            None => dict!(py, {"detail" => string(&f)?}),
        },
    };
    let sent = got.map(|r| r.get_item("sent")).transpose()?.flatten();
    let stop = limit_stop(
        connection,
        &fail,
        !sent.is_some_and(|s| is_bool(&s, false)),
        now,
    )?;
    // (A saved agent is said by its name alone: "Security Reviewer could not answer".)
    let name_ = if own {
        name.clone()
    } else {
        say!("The ", name)
    };
    let why = match some(&fail, "detail")? {
        Some(why) => Some(why),
        None => some(&fail, "message")?,
    };
    let summary = match &stop {
        Some(stop) => named(&text_at(stop, "error")?, "The {name}", &name_),
        None => {
            let why = why.map_or_else(|| Ok("no detail".into()), |w| string(&w))?;
            say!(name_, " could not answer: ", why)
        }
    };
    let out = dict!(py, {
        "guest" => id, "name" => name, "verdict" => "none", "at" => now, "summary" => &summary,
        "points" => PyList::empty(py), "failed" => true,
    });
    if let Some(stop) = stop {
        stop.set_item("error", summary)?;
        out.set_item("stop", stop)?;
    }
    Ok(out)
}

// Returns: (the card kept of an agent's turn that ended, None for one that had nothing to add; its reply).
// Inputs: ``agent`` (its id, its name, whether it is the person's own); ``r`` what its session answered; ``row`` its row in
//   the chat; ``card`` the verdict it gave; ``may_pass`` whether it may stay quiet; ``about`` (the card's id, when it is,
//   what it was asked).
#[pyfunction]
fn card_of<'py>(
    doc: &Dict<'py>,
    agent: (Text, Text, bool),
    r: &Any<'py>,
    row: &Dict<'py>,
    card: &Dict<'py>,
    may_pass: bool,
    about: (Any<'py>, Any<'py>, Any<'py>),
) -> PyResult<(Option<Dict<'py>>, Text)> {
    let py = doc.py();
    let (id, name, own) = (&agent.0, &agent.1, agent.2);
    let (card_id, now, asked) = about;
    let connection = super::say::at(row, "connection")?;
    let got = as_dict(r);
    let status = got
        .as_ref()
        .map(|r| r.get_item("status"))
        .transpose()?
        .flatten();
    let done = got
        .as_ref()
        .filter(|_| status.is_some_and(|s| crate::data::is(&s, "completed")));
    let mut reply = done
        .map_or_else(|| Ok(Text::default()), |r| text_at(r, "text"))?
        .trimmed();
    if may_pass && done.is_some() && passed(reply.clone().into_pyobject(py)?.as_any())? {
        return Ok((None, reply));
    }
    let out = if done.is_none() {
        failed((id, name, own), r, &connection, &now)?
    } else if own {
        // Its answer is its card, so it reaches Haskap with its next turn; the chat shows its words.
        let mut summary = first(&reply, 1500);
        if summary.is_empty() {
            summary = say!(name, " answered with nothing.");
        }
        dict!(py, {
            "guest" => id, "name" => name, "verdict" => "answered", "kind" => AGENT, "at" => &now,
            "summary" => summary, "points" => PyList::empty(py),
        })
    } else if card.is_empty() {
        dict!(py, {
            "guest" => id, "name" => name, "verdict" => "none", "at" => &now,
            "summary" => say!("The ", name, " answered but gave no verdict."), "points" => PyList::empty(py),
        })
    } else {
        if reply.is_empty() {
            // A runtime keeps only what it wrote after its last tool call: one that wrote nothing after its verdict
            // still says its card's words, so the person and the other agents have them.
            let mut said = vec![super::say::word(card, "summary")?];
            said.extend(words(card, "points")?.iter().map(|p| say!("- ", p)));
            reply = join("\n", &said);
        }
        let out = dict!(py, {"guest" => id, "name" => name, "at" => &now});
        out.update(card.as_mapping())?;
        out
    };
    let by = got
        .map(|r| some(&r, "by"))
        .transpose()?
        .flatten()
        .unwrap_or_else(|| connection.clone());
    let family = if by.eq(&connection)? {
        row.get_item("family")?
            .unwrap_or_else(|| Text::default().into_pyobject(py).unwrap().into_any())
    } else {
        call(py, "harness.haskap_agents.spread", "family", (&by,))?
    };
    let version = some(&dict_at(doc, "task")?, "version")?.map_or(Ok(0), |v| count(&v))?;
    out.set_item("id", card_id)?;
    out.set_item("connection", by)?;
    out.set_item("family", family)?;
    out.set_item("cross_family", some(row, "cross_family")?.is_some())?;
    out.set_item("task_version", version)?;
    out.set_item("asked", asked)?;
    if own {
        out.set_item("kind", AGENT)?;
    }
    Ok((Some(out), reply))
}

// Returns: What agent ``card`` says, for the areas it may land in: its words, its verdict's summary and its points.
#[pyfunction]
fn all_said(card: &Dict<'_>) -> PyResult<Text> {
    let mut all = vec![text_at(card, "said")?, text_at(card, "summary")?];
    all.extend(words(card, "points")?);
    Ok(join(" ", &all))
}

// ----------------------------------------------------------------- its question for the person

// Returns: The question of an agent's ask_you call ``a``: (the question, "" for none; its answers to choose from, each
//   {"label", "detail"}).
#[pyfunction]
fn question<'py>(a: &Dict<'py>) -> PyResult<(Text, Vec<Dict<'py>>)> {
    let py = a.py();
    let line =
        |held: &Dict<'_>, key, long| Ok::<_, PyErr>(first(&text_at(held, key)?.squeezed(), long));
    let mut answers = vec![];
    for o in items_at(a, "options")?.into_iter().take(OPTIONS) {
        if o.is_truthy()? {
            let o = dict_of(o)?;
            let label = line(&o, "label", 120)?;
            if !label.is_empty() {
                answers.push(dict!(py, {"label" => label, "detail" => line(&o, "detail", 240)?}));
            }
        }
    }
    Ok((line(a, "question", 400)?, answers))
}

// Returns: The person's answer to question ``q``: their own words ``answer``, else those of the option ``choice`` (an
//   index), "" for neither. An @all the agent wrote asks no one.
#[pyfunction]
fn answer_words(q: &Dict<'_>, choice: &Any<'_>, answer: &Any<'_>) -> PyResult<Text> {
    let said = crate::data::text(answer)?.trimmed();
    if !said.is_empty() || !choice.is_instance_of::<PyInt>() || choice.is_instance_of::<PyBool>() {
        return Ok(said);
    }
    let at = choice.extract::<usize>().ok();
    let options = items_at(q, "options")?;
    let Some(chosen) = at.and_then(|at| options.get(at)) else {
        return Ok(said);
    };
    Ok(floor::no_one(&text_if(
        dict_of(chosen.clone())?.get_item("label")?,
    )?))
}

// Returns: Whether ``text`` calls the person ("@you").
#[pyfunction]
fn asks_you(text: &Any<'_>) -> PyResult<bool> {
    let (_, [text]) = Halves::of([text])?;
    Ok(text.contains('@') && YOU.is_in(&text))
}

// Returns: ``text`` without its "@you", as a notification says it.
#[pyfunction]
fn without_you<'py>(text: &Any<'py>) -> PyResult<Text> {
    let (halves, [said]) = Halves::of([text])?;
    let said: Text = halves.back(text.py(), &YOU.swap(&said, ""))?.extract()?;
    Ok(first(&said.trimmed(), 300))
}

// ----------------------------------------------------------------- what Haskap is asked

// Returns: "Critic", "Critic and Reviewer", "Critic, Reviewer and Red team".
#[pyfunction]
fn and_names(names: Vec<Text>) -> Text {
    match names.split_last() {
        Some((last, before)) if !before.is_empty() => say!(join(", ", before), " and ", last),
        _ => join("", &names),
    }
}

// Returns: What Haskap is told after the agents ``names`` spoke: to answer their verdicts, or, for those that ``joined`` in
//   by themselves, to propose a change or say why not.
#[pyfunction]
fn to_reply(names: Vec<Text>, joined: bool) -> Text {
    let who = join(", ", &names);
    let its = if names.len() == 1 { "its" } else { "their" };
    if joined {
        return say!(
            "[System] ",
            who,
            " joined in above with concerns (something landed in ",
            its,
            " area). If the run should change, propose the change with propose_task for the person to apply; \
             otherwise say in a sentence why not."
        );
    }
    // (Its reply is what it writes after its last tool call, as every runtime's answer is: the plan first, then the
    // reply, so the reply is kept.)
    say!(
        "[System] ",
        who,
        " gave ",
        its,
        " verdict above. If the plan should change, first revise it with \
         propose_task (the person applies it); then reply to the critique in the conversation in a few sentences, \
         saying what changed and why."
    )
}

// What harness/haskap_agents/groupchat.py calls.
#[pymodule(name = "group_said")]
pub mod part {
    #[pymodule_export]
    use super::{
        all_said, and_names, answer_words, area_of, asks_you, brief, card_of, command, limit_stop,
        may_show, passed, question, to_reply, verdict, without_you,
    };
    #[pymodule_export]
    const PASS: &str = super::PASS;
    #[pymodule_export]
    const JOIN: &str = super::JOIN;
    #[pymodule_export]
    const CARRIED: &str = super::CARRIED;
    #[pymodule_export]
    const EVENT: &str = super::EVENT;
    #[pymodule_export]
    const DISCUSS: &str = super::DISCUSS;
    #[pymodule_export]
    const OPTIONS: usize = super::OPTIONS;
    #[pymodule_export]
    const AREA_CHARS: usize = super::AREA_CHARS;
}
