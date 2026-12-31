// harness/platform/shared/native/src/catalog/custom.rs
// Purpose: What a person's own agent may hold: its fields tidied and checked, each problem said in one sentence, and the
//   built-in agent whose tables it is read by. (The tables of what is allowed, the record and its store are Python's.)
// Used by: harness/catalog/custom.py.

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyString, PyTuple};

use crate::data::{Any, Dict, as_dict, call, dict, some, string, text_at};
use crate::entries::kinds;
use crate::py::{Text, joined};

const CUSTOM: &str = "harness.catalog.custom";

// Returns: The table ``name`` of harness/catalog/custom.py.
fn table<'py>(py: Python<'py>, name: &str) -> PyResult<Any<'py>> {
    py.import(CUSTOM)?.getattr(name)
}

// Returns: ``value`` as a list when it is a list or a tuple.
fn listed<'py>(value: &Any<'py>) -> Option<Vec<Any<'py>>> {
    if let Ok(list) = value.cast::<PyList>() {
        return Some(list.iter().collect());
    }
    value.cast::<PyTuple>().ok().map(|t| t.iter().collect())
}

// Returns: ``value`` as a text when it is one.
fn a_text(value: &Any<'_>) -> PyResult<Option<Text>> {
    value
        .cast::<PyString>()
        .ok()
        .map(|s| s.extract())
        .transpose()
}

// Returns: How many characters ``text`` has.
fn length(text: &Text) -> usize {
    text.as_ref().iter().filter(|b| *b & 0xC0 != 0x80).count()
}

// Returns: Whether ``text`` has no control character but tabs and line ends.
fn is_plain(text: &Text) -> bool {
    let line = |b: &u8| matches!(b, b'\t' | b'\n' | b'\r');
    text.as_ref()
        .iter()
        .all(|b| line(b) || !b.is_ascii_control())
}

// Returns: Whether one of ``all`` is there twice. Errors: TypeError for what cannot be compared so.
fn twice<'py>(py: Python<'py>, all: &[Any<'py>]) -> PyResult<bool> {
    Ok(PySet::new(py, all)?.len() != all.len())
}

// Returns: ``all`` with ", " between them.
fn with_commas(all: &[Text]) -> Text {
    let mut out = Text::default();
    for (i, one) in all.iter().enumerate() {
        if i > 0 {
            out.push(", ");
        }
        out.push(one);
    }
    out
}

// Returns: The built-in profile a custom agent's tables (model order, demand, Web search default, side) are read by:
//   its template when it has one, else from its capabilities. Grants nothing. (custom.home_of says which.)
// Errors: TypeError for capabilities that cannot be in a set.
#[pyfunction]
fn home_of<'py>(template: &Any<'py>, capabilities: &Any<'py>) -> PyResult<Any<'py>> {
    let py = template.py();
    if table(py, "TEMPLATES")?.contains(template)? {
        return Ok(template.clone());
    }
    if table(py, "BUILTIN_IDS")?.contains(template)? {
        // Copied from one of Haskap's own capability agents: ranked as that agent is.
        let own = call(py, CUSTOM, "builtin_agent", (template,))?;
        if !own.is_none() {
            return own.getattr("home");
        }
    }
    let has = PySet::empty(py)?;
    if capabilities.is_truthy()? {
        for one in capabilities.try_iter()? {
            has.add(one?)?;
        }
    }
    for (capability, home) in [
        ("browser", "browser-acceptance"),
        ("edit_files", "builder"),
        ("run_commands", "reviewer-architecture"),
        ("read_files", "research"),
        ("see_images", "visual-inspector"),
    ] {
        if has.contains(capability)? {
            return Ok(PyString::new(py, home).into_any());
        }
    }
    Ok(PyString::new(py, "coordinator").into_any())
}

// Returns: ``fields`` with its texts stripped, its lists as lists and its limits without empty ones, for checking and
//   saving; every key is kept as given.
#[pyfunction]
fn clean<'py>(fields: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = fields.py();
    let out = PyDict::new(py);
    out.update(fields.cast()?)?;
    for field in table(py, "LENGTHS")?.try_iter()? {
        let field = field?;
        if let Some(text) = out
            .get_item(&field)?
            .map(|v| a_text(&v))
            .transpose()?
            .flatten()
        {
            out.set_item(field, text.trimmed())?;
        }
    }
    for field in ["inputs", "outputs", "capabilities", "skills", "tools"] {
        let Some(rows) = out.get_item(field)?.and_then(|v| listed(&v)) else {
            continue;
        };
        let copied = |row: Any<'py>| match as_dict(&row) {
            Some(row) => row.copy().map(Bound::into_any),
            None => Ok(row),
        };
        let rows = if ["capabilities", "tools"].contains(&field) {
            rows
        } else {
            rows.into_iter().map(copied).collect::<PyResult<_>>()?
        };
        out.set_item(field, PyList::new(py, rows)?)?;
    }
    if let Some(limits) = out.get_item("limits")?.and_then(|v| as_dict(&v)) {
        let set = PyDict::new(py);
        for (k, v) in limits.iter().filter(|(_, v)| !v.is_none()) {
            set.set_item(k, v)?;
        }
        out.set_item("limits", set)?;
    }
    Ok(out)
}

// Returns: What is wrong with the inputs an agent expects, or the ``outputs`` it makes, None when they are sound: kinds
//   Haskap knows, each once, its texts of at most 60 characters, and no output that only Haskap makes.
fn refs_problem(rows: &Any<'_>, outputs: bool) -> PyResult<Option<Text>> {
    let py = rows.py();
    let Some(rows) = listed(rows) else {
        return Ok(Some("Must be a list.".into()));
    };
    let keys = table(py, "REF_KEYS")?;
    let mut seen: Vec<Text> = Vec::new();
    for row in rows {
        let row = as_dict(&row);
        let mut known = row
            .as_ref()
            .is_some_and(|r| r.contains("kind").is_ok_and(|k| k));
        for key in row.iter().flat_map(|r| r.keys()) {
            known = known && keys.contains(key)?;
        }
        let Some(row) = row.filter(|_| known) else {
            let keys: Vec<Text> = keys.extract()?;
            let keys = with_commas(&keys);
            return Ok(Some(joined(&[&"Each one is {", &keys, &"} with a kind."])));
        };
        let kind = row.as_any().get_item("kind")?;
        let Some(id) = a_text(&kind)?.filter(|k| k.plain().is_some_and(kinds::is_known)) else {
            let shown: Text = kind.repr()?.extract()?;
            let said = [
                &"Haskap does not know the kind ",
                &shown as &dyn AsRef<[u8]>,
            ];
            return Ok(Some(joined(&[&joined(&said), &". Choose from the list."])));
        };
        let words = |f: fn(String) -> Result<String, String>| {
            f(id.plain().unwrap_or_default().to_owned()).map_err(crate::raised)
        };
        if seen.contains(&id) {
            return Ok(Some(joined(&[&words(kinds::words)?, &" is listed twice."])));
        }
        for field in ["name", "format"] {
            let sound = match row.get_item(field)? {
                None => true,
                Some(v) => a_text(&v)?.is_some_and(|v| length(&v) <= 60 && is_plain(&v)),
            };
            if !sound {
                let said = format!("A {field} is plain text of at most 60 characters.");
                return Ok(Some(said.into()));
            }
        }
        if let Some(required) = row.get_item("required")?
            && !required.is_instance_of::<PyBool>()
        {
            return Ok(Some("Required is on or off.".into()));
        }
        if outputs {
            let why = words(kinds::agent_output_problem)?;
            if !why.is_empty() {
                return Ok(Some(why.into()));
            }
        }
        seen.push(id);
    }
    Ok(None)
}

// Returns: The entry and the skill a carried skill ``row`` names, None when it is no {entry, skill}.
fn skill_of(row: &Any<'_>) -> PyResult<Option<(Text, Text)>> {
    let Some(row) = as_dict(row).filter(|r| r.len() == 2) else {
        return Ok(None);
    };
    let at = |key: &str| row.get_item(key)?.map_or(Ok(None), |v| a_text(&v));
    Ok(at("entry")?.zip(at("skill")?))
}

// Returns: What is wrong with the skills an agent carries, None when they are sound: each once, and one its skill pack
//   offers, from a pack that is installed (catalog_view.skill_problem).
fn skills_problem(rows: &Any<'_>) -> PyResult<Option<Text>> {
    let py = rows.py();
    let Some(rows) = listed(rows) else {
        return Ok(Some("Must be a list of skills.".into()));
    };
    let most: usize = table(py, "MAX_SKILLS")?.extract()?;
    if rows.len() > most {
        return Ok(Some(
            format!("An agent carries at most {most} skills.").into(),
        ));
    }
    let record = table(py, "SkillRef")?;
    let mut seen: Vec<(Text, Text)> = Vec::new();
    for mut row in rows {
        if row.is_instance(&record)? {
            row = row.call_method0("model_dump")?;
        }
        let Some((entry, skill)) = skill_of(&row)? else {
            let said = "Each skill is {entry, skill}: a skill pack and one of its skills.";
            return Ok(Some(said.into()));
        };
        let twice = seen.iter().any(|s| s.0 == entry && s.1 == skill);
        if twice {
            return Ok(Some(joined(&[&"The skill ", &skill, &" is listed twice."])));
        }
        let view = "harness.haskap_agents.catalog_view";
        let why = call(py, view, "skill_problem", (&entry, &skill))?;
        if why.is_truthy()? {
            return Ok(Some(joined(&[&skill, &": ", &string(&why)?])));
        }
        seen.push((entry, skill));
    }
    Ok(None)
}

// Returns: What is wrong with the custom entries an agent has as tools, None when they are sound: each once, and one that
//   can be used now (harness.custom_entries.tools.usable).
fn tools_problem(ids: &Any<'_>) -> PyResult<Option<Text>> {
    let py = ids.py();
    let texts = |all: &Vec<Any<'_>>| all.iter().all(|i| i.is_instance_of::<PyString>());
    let Some(ids) = listed(ids).filter(texts) else {
        return Ok(Some("Must be a list of custom entries.".into()));
    };
    let most: usize = table(py, "MAX_TOOLS")?.extract()?;
    if ids.len() > most {
        let said = format!("An agent has at most {most} custom entries as tools.");
        return Ok(Some(said.into()));
    }
    if twice(py, &ids)? {
        return Ok(Some("A custom entry is listed twice.".into()));
    }
    for id in ids {
        let why = call(py, "harness.custom_entries.tools", "usable", (&id,))?.get_item(1)?;
        if !why.is_none() {
            return Ok(Some(joined(&[&string(&id)?, &": ", &string(&why)?])));
        }
    }
    Ok(None)
}

// Returns: What is wrong with the capabilities ``caps`` of an agent, None when they are sound: ones Haskap knows, each
//   once, each with those it needs.
fn capabilities_problem<'py>(
    py: Python<'py>,
    caps: Option<&Vec<Any<'py>>>,
) -> PyResult<Option<Text>> {
    let texts = |all: &&Vec<Any<'py>>| all.iter().all(|c| c.is_instance_of::<PyString>());
    let Some(caps) = caps.filter(texts) else {
        return Ok(Some("Must be a list of tools.".into()));
    };
    let known = table(py, "CAPABILITIES_SELECTABLE")?;
    let mut unknown = Vec::new();
    for cap in caps {
        if !known.contains(cap)? {
            unknown.push(cap.repr()?.extract::<Text>()?);
        }
    }
    if !unknown.is_empty() {
        let end = ". Choose its tools from the list again.";
        let said = joined(&[&"Haskap does not know ", &with_commas(&unknown), &end]);
        return Ok(Some(said));
    }
    if twice(py, caps)? {
        return Ok(Some("A tool is listed twice.".into()));
    }
    let given = PyList::new(py, caps)?;
    for cap in caps {
        let what = known.get_item(cap)?;
        let mut lacking = Vec::new();
        for needed in what.getattr("requires")?.try_iter()? {
            let needed = needed?;
            if !given.contains(&needed)? {
                lacking.push(needed);
            }
        }
        if !lacking.is_empty() {
            let label = string(&what.getattr("label")?)?;
            let them = if lacking.len() == 1 { "it" } else { "them" };
            let names = call(py, "harness.catalog.protocols", "labels", (lacking,))?;
            let turn = format!(". Turn {them} on too.");
            let said = joined(&[&label, &" needs ", &string(&names)?, &turn]);
            return Ok(Some(said));
        }
    }
    Ok(None)
}

// Returns: What is wrong with the ``limits`` of an agent whose home profile is ``home``, None when they are sound: whole
//   numbers up to what the home's own bounds are (custom.limits_max).
fn limits_problem(limits: Option<Any<'_>>, home: &Any<'_>) -> PyResult<Option<Text>> {
    let limits = match limits.map(|l| as_dict(&l).ok_or(())) {
        None => return Ok(None),
        Some(Ok(limits)) => limits,
        Some(Err(())) => {
            let said = "Must be requests per call and minutes per call.";
            return Ok(Some(said.into()));
        }
    };
    let py = limits.py();
    let tops = if home.is_none() {
        PyDict::new(py)
    } else {
        call(py, CUSTOM, "limits_max", (home,))?.cast_into()?
    };
    let fields = [
        ("requests_per_call", "Requests per call"),
        ("timeout_minutes", "Minutes per call"),
    ];
    for (key, words) in fields {
        let Some(asked) = limits.get_item(key)?.filter(|v| !v.is_none()) else {
            continue;
        };
        let top: i64 = tops.get_item(key)?.map_or(Ok(0), |t| t.extract())?;
        let whole =
            asked.is_instance_of::<pyo3::types::PyInt>() && !asked.is_instance_of::<PyBool>();
        if !whole || !asked.extract::<i64>().is_ok_and(|n| (1..=top).contains(&n)) {
            return Ok(Some(format!("{words} can be from 1 to {top}.").into()));
        }
    }
    for key in limits.keys() {
        if !fields.iter().any(|(known, _)| crate::data::is(&key, known)) {
            let said = "Only requests per call and minutes per call can be set.";
            return Ok(Some(said.into()));
        }
    }
    Ok(None)
}

// What is wrong with an agent, one sentence a field at most.
struct Problems<'py>(Vec<Dict<'py>>, Vec<&'static str>);

impl<'py> Problems<'py> {
    // Keeps ``said`` of ``field``, unless something was said of it before.
    fn add(&mut self, py: Python<'py>, field: &'static str, said: Option<Text>) -> PyResult<()> {
        if let Some(said) = said
            && !self.1.contains(&field)
        {
            self.1.push(field);
            self.0
                .push(dict!(py, {"field" => field, "message" => said}));
        }
        Ok(())
    }
}

// The fields that are text.
const TEXTS: [&str; 6] = [
    "name",
    "description",
    "purpose",
    "instructions",
    "inputs_note",
    "outputs_note",
];

// Returns: What stops an agent with the fields ``data`` from being saved in the library ``cat``: [{"field", "message"}],
//   [] when nothing does. ``names``: the other agents' names in lower case, None to not look at the name for that.
//   (custom.problems says it.)
#[pyfunction]
fn problems<'py>(
    data: &Dict<'py>,
    cat: &Any<'py>,
    names: Option<Any<'py>>,
) -> PyResult<Vec<Dict<'py>>> {
    let py = data.py();
    let mut out = Problems(Vec::new(), Vec::new());
    let known = table(py, "EDITABLE")?;
    for field in data.keys() {
        if !known.contains(&field)? {
            let shown: Text = field.repr()?.extract()?;
            let said = joined(&[&"Haskap does not know the field ", &shown, &"."]);
            out.0.push(dict!(py, {"field" => field, "message" => said}));
        }
    }
    let lengths = table(py, "LENGTHS")?;
    for field in TEXTS {
        let (least, most): (usize, usize) = lengths.get_item(field)?.extract()?;
        let text = match data.get_item(field)? {
            None => Some(Text::default()),
            Some(v) => a_text(&v)?,
        };
        let said = match text {
            None => Some("Must be text.".into()),
            Some(text) if !(least..=most).contains(&length(&text.trimmed())) => {
                Some(if least > 0 {
                    format!("Use {least} to {most} characters.").into()
                } else {
                    format!("Use at most {most} characters.").into()
                })
            }
            Some(text) if !is_plain(&text) => Some("Use plain text only.".into()),
            Some(_) => None,
        };
        out.add(py, field, said)?;
    }
    let profiles: Dict<'py> = cat.getattr("profiles")?.cast_into()?;
    if let Some(names) = names {
        let name = text_at(data, "name")?.trimmed().lower(py)?;
        let mut taken = !name.is_empty() && names.contains(&name)?;
        for profile in profiles.values().iter().filter(|_| !name.is_empty()) {
            taken = taken || string(&profile.getattr("name")?)?.lower(py)? == name;
        }
        let said = "An agent with this name exists. Choose another name.";
        out.add(py, "name", taken.then(|| said.into()))?;
    }
    let none = PyString::new(py, "").into_any();
    let template = data.get_item("template")?.unwrap_or(none.clone());
    let is_text = template.is_instance_of::<PyString>();
    let sound = is_text
        && (template.is_empty()?
            || table(py, "BUILTIN_IDS")?.contains(&template)?
            || (table(py, "TEMPLATES")?.contains(&template)? && profiles.contains(&template)?));
    let said = "Start from a built-in agent in the list, or from blank.";
    out.add(py, "template", (!sound).then(|| said.into()))?;
    let caps = match data.get_item("capabilities")? {
        None => Some(Vec::new()),
        Some(caps) => listed(&caps),
    };
    let said = capabilities_problem(py, caps.as_ref())?;
    out.add(py, "capabilities", said)?;
    for (field, outputs) in [("inputs", false), ("outputs", true)] {
        if let Some(rows) = data.get_item(field)? {
            out.add(py, field, refs_problem(&rows, outputs)?)?;
        }
    }
    if let Some(rows) = data.get_item("skills")? {
        out.add(py, "skills", skills_problem(&rows)?)?;
    }
    if let Some(ids) = data.get_item("tools")? {
        out.add(py, "tools", tools_problem(&ids)?)?;
    }
    let kinds = table(py, "WORK_KINDS")?;
    let work = some(data, "work_kind")?.filter(|w| w.is_instance_of::<PyString>());
    if !work.map_or(Ok(false), |w| kinds.contains(w))? {
        let kinds = with_commas(&kinds.extract::<Vec<Text>>()?);
        let said = joined(&[&"Choose one of: ", &kinds, &"."]);
        out.add(py, "work_kind", Some(said))?;
    }
    let caps = PyList::new(py, caps.unwrap_or_default())?.into_any();
    let home = home_of(if is_text { &template } else { &none }, &caps)?;
    let home = profiles.get_item(home)?.unwrap_or(py.None().into_bound(py));
    out.add(
        py,
        "limits",
        limits_problem(data.get_item("limits")?, &home)?,
    )?;
    Ok(out.0)
}

// What harness/catalog/custom.py calls of the checks of a person's own agent.
#[pymodule(name = "custom")]
pub mod part {
    #[pymodule_export]
    use super::{clean, home_of, problems};
}
