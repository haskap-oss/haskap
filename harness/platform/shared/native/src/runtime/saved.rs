// harness/platform/shared/native/src/runtime/saved.rs
// Purpose: The model chains a person saved for their agents, as their files hold them: a selection and a chain put in
//   order, who chose each (the person, the recommended setup, or nobody recorded), what applying the recommended setup
//   would do to each and the lines that say it. (The files are read and written in Python.)
// Used by: harness/runtime/agent_profiles.py, harness/runtime/profile_defaults.py.

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

use crate::data::{Any, Dict, as_dict, dict, dict_at, is, items_at, some, string, text_at};
use crate::py::{Text, joined};

// Returns: A selection as {"route", "model"}, or None when ``sel`` is no dict or has no model. One without a route has
//   the connection its model's reference begins with (the API one, never a subscription). The route is not checked here.
#[pyfunction]
fn normalise<'py>(sel: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    let Some(sel) = as_dict(sel) else {
        return Ok(None);
    };
    let model = text_at(&sel, "model")?.trimmed();
    if model.is_empty() {
        return Ok(None);
    }
    let mut route = text_at(&sel, "route")?.trimmed();
    if route.is_empty() {
        route = model.halves().map(|(head, _)| head).unwrap_or_default();
    }
    Ok(Some(dict!(sel.py(), {"route" => route, "model" => model})))
}

// Returns: The sound selections among ``rows``, at most ``most``.
#[pyfunction]
fn selections<'py>(rows: Vec<Any<'py>>, most: usize) -> PyResult<Vec<Dict<'py>>> {
    let sound = rows.iter().filter_map(|row| normalise(row).transpose());
    sound.take(most).collect()
}

// Returns: The backups saved entry ``row`` lists, [] for what is no list.
fn listed<'py>(row: &Dict<'py>) -> PyResult<Vec<Any<'py>>> {
    let listed = row.get_item("backups")?;
    let listed = listed.and_then(|b| b.cast_into::<PyList>().ok());
    Ok(listed.map(|b| b.iter().collect()).unwrap_or_default())
}

// Returns: (the primary, the backups, at most ``most``) of saved entry ``row``, or None when it has no sound primary.
#[pyfunction]
fn entry<'py>(row: &Any<'py>, most: usize) -> PyResult<Option<(Dict<'py>, Vec<Dict<'py>>)>> {
    let Some(row) = as_dict(row) else {
        return Ok(None);
    };
    let primary = match row.get_item("primary")? {
        Some(primary) => normalise(&primary)?,
        None => None,
    };
    let Some(primary) = primary else {
        return Ok(None);
    };
    Ok(Some((primary, selections(listed(&row)?, most)?)))
}

// Returns: The sound selections of saved entry ``row``, its primary first; [] for what is no dict.
#[pyfunction]
fn chain_of<'py>(row: Option<Any<'py>>) -> PyResult<Vec<Dict<'py>>> {
    let Some(row) = row.as_ref().and_then(as_dict) else {
        return Ok(Vec::new());
    };
    let mut all: Vec<_> = row.get_item("primary")?.into_iter().collect();
    all.extend(listed(&row)?);
    selections(all, usize::MAX)
}

// Returns: ``v`` as a time stamp when it is a finite number (no true or false), else None: a damaged one equals none.
#[pyfunction]
fn stamp(v: Option<Any<'_>>) -> PyResult<Option<f64>> {
    let number = |v: &Any<'_>| {
        (v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
            && !v.is_instance_of::<PyBool>()
    };
    match v.filter(number) {
        Some(v) => Ok(Some(v.extract::<f64>()?).filter(|n| n.is_finite())),
        None => Ok(None),
    }
}

// Returns: Whether the saved_at of ``raw[pid]`` and stamp ``other`` are the same number.
#[pyfunction]
fn same_stamp<'py>(raw: &Dict<'py>, pid: &Any<'py>, other: Option<Any<'py>>) -> PyResult<bool> {
    let row = raw.get_item(pid)?.and_then(|r| as_dict(&r));
    let mine = match row {
        Some(row) => stamp(row.get_item("saved_at")?)?,
        None => None,
    };
    Ok(mine.is_some() && mine == stamp(other)?)
}

// Returns: Who chose the saved chain of ``pid`` in ``raw``: "empty" (there is none); "recommended" (its chain and its
//   saved_at are what an automatic fill or Apply wrote, by ``marks``); "custom" (``state``'s owner record is of it, or
//   there is no state to ask); else "unknown" (no record of who chose it).
#[pyfunction]
#[pyo3(signature = (pid, raw, marks, state=None))]
fn standing<'py>(
    pid: &Any<'py>,
    raw: &Dict<'py>,
    marks: &Dict<'py>,
    state: Option<Dict<'py>>,
) -> PyResult<&'static str> {
    let chain = chain_of(raw.get_item(pid)?)?;
    if chain.is_empty() {
        return Ok("empty");
    }
    if let Some(mark) = marks.get_item(pid)?.and_then(|m| as_dict(&m))
        && let Some(Ok(had)) = mark.get_item("chain")?.map(|c| c.cast_into::<PyList>())
    {
        let had = PyList::new(pid.py(), had.iter().filter(|x| as_dict(x).is_some()))?;
        if PyList::new(pid.py(), &chain)?.eq(had)?
            && same_stamp(raw, pid, mark.get_item("saved_at")?)?
        {
            return Ok("recommended");
        }
    }
    let Some(state) = state else {
        return Ok("custom");
    };
    let owner = state.get_item("owner")?.and_then(|o| as_dict(&o));
    let saved = owner.map(|o| o.get_item(pid)).transpose()?.flatten();
    Ok(if saved.is_some() && same_stamp(raw, pid, saved)? {
        "custom"
    } else {
        "unknown"
    })
}

// Returns: {profile: {"chain", "saved_at"}} of what the recommended setup or, over it, an automatic fill wrote.
#[pyfunction]
fn marks<'py>(state: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(state.py());
    for key in ["recommended", "auto"] {
        for (pid, mark) in dict_at(state, key)? {
            if as_dict(&mark).is_some() {
                out.set_item(pid, mark)?;
            }
        }
    }
    Ok(out)
}

// Takes what has the wrong type out of ``state`` (the state file's object): it then reads as never recorded. ``lists``
//   hold texts, ``maps`` are objects and ``rows`` hold objects.
#[pyfunction]
fn only_sound<'py>(
    state: &Dict<'py>,
    lists: Vec<Text>,
    maps: Vec<Text>,
    rows: Vec<Text>,
) -> PyResult<()> {
    for key in maps {
        if state.get_item(&key)?.is_some_and(|v| as_dict(&v).is_none()) {
            state.del_item(key)?;
        }
    }
    for (keys, texts) in [(lists, true), (rows, false)] {
        for key in keys {
            let Some(held) = state.get_item(&key)? else {
                continue;
            };
            let Ok(held) = held.cast_into::<PyList>() else {
                state.del_item(key)?;
                continue;
            };
            let sound = |x: &Any<'py>| {
                if texts {
                    x.is_instance_of::<PyString>()
                } else {
                    as_dict(x).is_some()
                }
            };
            state.set_item(key, PyList::new(state.py(), held.iter().filter(sound))?)?;
        }
    }
    Ok(())
}

// Says of each agent of ``agents`` (a proposal's) who chose its saved chain ("standing") and what Apply does to it
//   ("action", in the ``words`` for it): fills an empty one and updates an earlier recommended one, but for those in
//   ``skipped``; replaces the person's own only when it is ``wanted``, and one nobody is recorded as choosing likewise.
// Inputs: ``held``: the profiles' entries, the marks and the state; ``asked``: (wanted, skipped).
// Returns: The changes, {"profile", "before", "after", "action"} each.
#[pyfunction]
fn decide<'py>(
    agents: Vec<Dict<'py>>,
    held: (Dict<'py>, Dict<'py>, Dict<'py>),
    asked: (Any<'py>, Any<'py>),
    words: Dict<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let (raw, marks, state) = held;
    let (wanted, skipped) = asked;
    let mut changes = Vec::new();
    for agent in agents {
        let at = |key: &str| agent.as_any().get_item(key);
        let pid = at("profile")?;
        let chosen = standing(&pid, &raw, &marks, Some(state.clone()))?;
        let action = if !at("proposed")?.is_truthy()? {
            "none"
        } else if !at("changed")?.is_truthy()? {
            "same"
        } else {
            match chosen {
                "empty" | "recommended" if skipped.contains(&pid)? => "skip",
                "empty" => "fill",
                "recommended" => "update",
                _ if wanted.contains(&pid)? => "replace",
                "custom" => "keep",
                _ => "unknown",
            }
        };
        agent.set_item("standing", chosen)?;
        agent.set_item("action", action)?;
        agent.set_item("action_words", words.as_any().get_item(action)?)?;
        if ["fill", "update", "replace"].contains(&action) {
            changes.push(dict!(agent.py(), {
                "profile" => pid,
                "before" => at("current")?,
                "after" => at("proposed")?,
                "action" => action,
            }));
        }
    }
    Ok(changes)
}

// Returns: ``all`` as texts, one after another with ", " between them.
fn listed_words(all: &[Text]) -> Text {
    let mut out = Text::default();
    for one in all {
        if !out.is_empty() {
            out.push(", ");
        }
        out.push(one);
    }
    out
}

// Returns: Proposal ``out`` as lines: of each agent its models in order, its reasoning setting, what Apply does and why;
//   then a line for each gap. (profile_defaults.mapping_lines says the form.)
#[pyfunction]
fn lines<'py>(out: &Dict<'py>) -> PyResult<Vec<Text>> {
    let of = |held: &Dict<'py>, key: &str| string(&held.as_any().get_item(key)?);
    let texts = |all: Vec<Any<'py>>| all.iter().map(string).collect::<PyResult<Vec<_>>>();
    let mut said = Vec::new();
    for agent in out.as_any().get_item("agents")?.try_iter()? {
        let agent: Dict<'py> = agent?.cast_into()?;
        let (name, reason) = (of(&agent, "name")?, of(&agent, "reason")?);
        if some(&agent, "proposed")?.is_none() {
            said.push(joined(&[&name, &": unchanged. ", &reason]));
            continue;
        }
        let mut labels = Vec::new();
        for position in items_at(&agent, "positions")? {
            let position: Dict<'py> = position.cast_into()?;
            let paid = is(&position.as_any().get_item("billing")?, "api");
            let mark = if paid {
                " (paid API, used only if enabled and approved)"
            } else {
                ""
            };
            labels.push(joined(&[&of(&position, "label")?, &mark]));
        }
        if labels.is_empty() {
            labels = texts(items_at(&agent, "proposed_labels")?)?;
        }
        let (first, more) = labels
            .split_first()
            .ok_or_else(|| pyo3::exceptions::PyIndexError::new_err("list index out of range"))?;
        let mut line = joined(&[&name, &": ", first]);
        if !more.is_empty() {
            line.push("; then ");
            line.push(listed_words(more));
        }
        if some(&agent, "reasoning_words")?.is_some() {
            line.push(". Reasoning: ");
            line.push(of(&agent, "reasoning_words")?);
        }
        if let Some(action) = some(&agent, "action")? {
            line.push(". ");
            line.push(of(&agent, "action_words")?);
            let shown = ["keep", "unknown", "replace", "update"];
            let now = texts(items_at(&agent, "current_labels")?)?;
            if shown.iter().any(|a| is(&action, a)) && !now.is_empty() {
                line.push("; now: ");
                line.push(listed_words(&now));
            }
        }
        line.push(". ");
        line.push(reason);
        said.push(line);
    }
    for gap in out.as_any().get_item("gaps")?.try_iter()? {
        said.push(joined(&[&"Note: ", &string(&gap?)?]));
    }
    Ok(said)
}

// What harness/runtime/agent_profiles.py and harness/runtime/profile_defaults.py call of what is saved.
#[pymodule(name = "saved")]
pub mod part {
    #[pymodule_export]
    use super::{
        chain_of, decide, entry, lines, marks, normalise, only_sound, same_stamp, selections,
        stamp, standing,
    };
}
