// harness/platform/shared/native/src/haskap_agents/plan_asks.rs
// Purpose: The questions Haskap asks before a plan and what their answers mean: its survey, the questions it words
//   itself (an entry's licence, an entry not installed, a saved key), and why a plan may not use an entry the person was
//   not asked about or said no to.
// Used by: harness/haskap_agents/planner.py, through harness/platform/shared/native/src/lib.rs.

use indexmap::{IndexMap, IndexSet};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};

use super::plan_checks::{only_dicts, or_empty};
use super::say::{at, dict_of, dicts, first, join, on, refused, repr, say, there, word};
use crate::data::{
    Any, Dict, as_dict, call, dict, dict_at, is, items_at, some, string, text, text_at,
};
use crate::py::Text;

const PLANNER: &str = "harness.haskap_agents.planner";
const AREAS: &str = "harness.entries.areas";
const REGISTRY: &str = "harness.entries.registry";
const QUEUE: &str = "harness.entries.install_queue";
// What answers a licence question allows the entry (harness/haskap_agents/planner.py has the same).
const ALLOWED: [&str; 2] = ["non-commercial", "allowed"];
// The value of a model question's option that leaves each step's model to Haskap.
const MIX: &str = "mix";
// The questions Haskap words itself, about a fact it must check before a plan: they do not count toward the most.
const CHECKED: [&str; 2] = ["licence", "install"];
const INSTALL_IT: &str = "install";

// A question as the survey keeps it, or why it cannot be asked.
type Asked<'py> = Result<Dict<'py>, Text>;

fn allowed(answer: Option<&Any<'_>>) -> bool {
    answer.is_some_and(|a| ALLOWED.iter().any(|w| is(a, w)))
}

fn named(of: &Any<'_>, name: &str) -> PyResult<Text> {
    string(&of.getattr(name)?)
}

fn option<'py>(py: Python<'py>, label: &Text, detail: &Text, value: &Text) -> PyResult<Dict<'py>> {
    Ok(dict!(py, {"label" => label, "detail" => detail, "value" => value}))
}

// ------------------------------------------------------------------ licences

// Returns: ``registry.get(id)``, None for an id that is none.
fn entry<'py>(py: Python<'py>, id: &Text) -> PyResult<Option<Any<'py>>> {
    match call(py, REGISTRY, "get", (id,)) {
        Ok(e) => Ok((!e.is_none()).then_some(e)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// Returns: The listed entry ``id``'s manifest, or that of a non-free part of one ("scientific-skills/rowan": manifest
//   nonfree_parts), its licence its own (areas.part); None for neither.
fn manifest<'py>(py: Python<'py>, id: &Text) -> PyResult<Option<Any<'py>>> {
    let (base, part) = id.halves().unwrap_or_else(|| (id.clone(), Text::default()));
    let Some(e) = entry(py, &base)? else {
        return Ok(None);
    };
    let m = e.getattr("manifest")?;
    if part.is_empty() {
        return Ok(Some(m));
    }
    if m.getattr("nonfree_parts")?.contains(&part)? {
        Ok(Some(call(py, AREAS, "part", (m, part))?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn manifest_of<'py>(py: Python<'py>, entry_id: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    manifest(py, &string(entry_id)?)
}

// Returns: The free entry offered instead of non-free ``m`` (harness.haskap_agents.planner.free_alternative).
#[pyfunction]
fn free_alternative<'py>(m: &Any<'py>, asked: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = m.py();
    let listed = match call(py, REGISTRY, "entries", ()) {
        Ok(listed) => dict_of(listed)?,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    let main = py.import(AREAS)?.getattr("MAIN")?;
    let is_main = |x: &Any<'py>| call(py, AREAS, "area", (x,))?.eq(&main);
    if asked.is_truthy()? {
        let Some(e) = listed.get_item(asked)?.filter(|e| !e.is_none()) else {
            return Ok(None);
        };
        let x = e.getattr("manifest")?;
        return Ok(is_main(&x)?.then_some(x));
    }
    let group = |x: &Any<'py>| text(&x.getattr("group")?);
    // (Never the entry a non-free part is of: it carries that part.)
    let (own, shelf, its) = (m.getattr("id")?, m.getattr("shelf")?, group(m)?);
    let of = m.getattr_opt("of")?;
    for e in listed.values() {
        let x = e.getattr("manifest")?;
        let id = x.getattr("id")?;
        let part_of = match &of {
            Some(of) => id.eq(of)?,
            None => is(&id, ""),
        };
        if !id.eq(&own)?
            && !part_of
            && x.getattr("shelf")?.eq(&shelf)?
            && group(&x)? == its
            && is_main(&x)?
        {
            return Ok(Some(x));
        }
    }
    Ok(None)
}

// Returns: The name the person knows the project ``project`` ({"path", "name"}) by: its name, else its folder's name;
//   "" for no project.
#[pyfunction]
fn project_name(project: &Any<'_>) -> PyResult<Text> {
    let Some(project) = as_dict(project) else {
        return Ok(Text::default());
    };
    let Some(path) = some(&project, "path")? else {
        return Ok(Text::default());
    };
    let name = text_at(&project, "name")?.trimmed();
    if !name.is_empty() {
        return Ok(name);
    }
    let path = call(project.py(), "pathlib", "Path", (string(&path)?,))?;
    path.getattr("name")?.extract()
}

// Returns: (what entry ``m``'s licence allows, how it limits its use).
fn terms(m: &Any<'_>) -> PyResult<(Text, Text)> {
    let licence = call(m.py(), AREAS, "limiting", (m,))?
        .getattr("upstream")?
        .getattr("licence")?;
    call(m.py(), AREAS, "terms", (licence,))?.extract()
}

fn shown(m: &Any<'_>) -> PyResult<Text> {
    let licence = m.getattr("upstream")?.getattr("licence")?;
    call(m.py(), AREAS, "shown", (licence,))?.extract()
}

fn licence_asked<'py>(
    entry_id: &Any<'py>,
    alternative: &Any<'py>,
    project: &Any<'py>,
) -> PyResult<Asked<'py>> {
    let py = entry_id.py();
    let Some(m) = manifest(py, &string(entry_id)?)? else {
        return Ok(Err(say!(
            "a licence question names a listed entry ('entry'), not ",
            repr(entry_id)?
        )));
    };
    let (id, name) = (named(&m, "id")?, named(&m, "name")?);
    let question = call(py, AREAS, "question", (&m,))?;
    if !question.is_truthy()? {
        return Ok(Err(say!(
            id,
            "'s licence (",
            shown(&m)?,
            ") does not limit its use: there is nothing to ask"
        )));
    }
    let instead = free_alternative(&m, alternative)?;
    if alternative.is_truthy()? && instead.is_none() {
        return Ok(Err(say!(
            repr(alternative)?,
            " is not a listed entry whose licence is free"
        )));
    }
    let (allows, limit) = terms(&m)?;
    // (The first answer confirms and names what it uses, "Yes, use CodeQL"; the free alternative, when there is one,
    // is the other clear answer: the run's licence card.)
    let without = say!("The plan will not use ", id, ".");
    let (yes, no) = if limit.is("non-commercial") {
        (
            option(
                py,
                &say!("Yes, use ", name, ": it is non-commercial"),
                &say!(allows, "."),
                &limit,
            )?,
            option(
                py,
                &"No, it is commercial".into(),
                &without,
                &"commercial".into(),
            )?,
        )
    } else {
        (
            option(
                py,
                &say!("Yes, use ", name),
                &"Its licence allows this work.".into(),
                &"allowed".into(),
            )?,
            option(
                py,
                &"No, or I do not know".into(),
                &without,
                &"not allowed".into(),
            )?,
        )
    };
    let opts = PyList::new(py, [&yes])?;
    let project = project_name(project)?;
    if !project.is_empty() {
        let keep = option(
            py,
            &say!("Yes, and remember for ", project),
            &say!(
                "Haskap will not ask again about ",
                name,
                " in this project's conversations. It can be forgotten from the plan."
            ),
            &word(&yes, "value")?,
        )?;
        keep.set_item("remember", true)?;
        opts.append(keep)?;
    }
    opts.append(no)?;
    if let Some(x) = instead {
        let other = named(&x, "name")?;
        opts.append(option(
            py,
            &say!("Use ", other, " instead"),
            &say!(other, " is free for any use (", shown(&x)?, ")."),
            &say!("use:", named(&x, "id")?),
        )?)?;
    }
    Ok(Ok(
        dict!(py, {"question" => question, "sets" => "licence", "entry" => id, "options" => opts}),
    ))
}

// Returns: (the question, "") or (None, why it cannot be asked), as Python has them.
fn pair<'py>(asked: Asked<'py>) -> (Option<Dict<'py>>, Text) {
    match asked {
        Ok(question) => (Some(question), Text::default()),
        Err(why) => (None, why),
    }
}

#[pyfunction]
fn licence_question<'py>(
    entry_id: Any<'py>,
    alternative: Any<'py>,
    project: Any<'py>,
) -> PyResult<(Option<Dict<'py>>, Text)> {
    Ok(pair(licence_asked(&entry_id, &alternative, &project)?))
}

// Returns: {skill name: its part} of the skills of listed entry ``id`` that are in one of its non-free parts (manifest
//   nonfree_parts, PackSkill.part), in their order; none for an entry without.
fn parts_of(py: Python<'_>, id: &Text) -> PyResult<IndexMap<Text, Text>> {
    let mut out = IndexMap::new();
    if id.is_empty() || id.contains("/") {
        return Ok(out);
    }
    let Some(m) = manifest(py, id)? else {
        return Ok(out);
    };
    let has = m.getattr_opt("nonfree_parts")?;
    if !has.is_some_and(|p| p.is_truthy().unwrap_or(false)) || m.getattr("pack")?.is_none() {
        return Ok(out);
    }
    for s in m.getattr("pack")?.getattr("skills")?.try_iter()? {
        let s = s?;
        let part = s.getattr("part")?;
        if part.is_truthy()? {
            out.insert(named(&s, "name")?, string(&part)?);
        }
    }
    Ok(out)
}

// Returns: The entries a plan step uses whose licences can limit it: its entry, and for a step that is one of the
//   person's saved agents, the skill packs that agent carries at the version the step pinned (a pack's licence binds the
//   work its skills do). A step of an entry with non-free parts is given their skills too: each part is asked about as
//   an entry is ("<entry>/<part>").
#[pyfunction]
fn licence_entries(py: Python<'_>, steps: Any<'_>) -> PyResult<Vec<Text>> {
    let steps = if steps.is_truthy()? {
        steps
    } else {
        PyList::empty(py).into_any()
    };
    let mut out: IndexSet<Text> = IndexSet::new();
    let every = call(
        py,
        "harness.haskap_agents.catalog_view",
        "every_agent",
        (steps,),
    )?;
    for st in dicts(Some(every))? {
        let id = text_at(&st, "entry")?;
        out.insert(id.clone());
        for (_, part) in parts_of(py, &id)? {
            out.insert(say!(id, "/", part));
        }
        let agent = dict_at(&st, "saved_agent")?;
        if !on(&agent, "id")? {
            continue;
        }
        let version = match some(&agent, "version")? {
            Some(v) => super::say::count(&v)?,
            None => 0,
        };
        let a = call(
            py,
            "harness.host.saved_agents",
            "at_version",
            (word(&agent, "id")?, version),
        )?;
        if a.is_none() {
            continue;
        }
        for k in a.getattr("skills")?.try_iter()? {
            let k = k?;
            let (pack, skill) = (named(&k, "entry")?, named(&k, "skill")?);
            out.insert(pack.clone());
            if let Some(part) = parts_of(py, &pack)?.get(&skill) {
                out.insert(say!(pack, "/", part));
            }
        }
    }
    out.shift_remove(&Text::default());
    Ok(out.into_iter().collect())
}

// Returns: The person's answer about ``eid`` that counts for conversation ``doc``, or None: the conversation's own
//   first, then the one remembered for its project (harness.haskap_agents.planner.licence_answer).
#[pyfunction]
fn licence_answer<'py>(doc: &Dict<'py>, eid: Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = doc.py();
    let project = or_empty(doc.get_item("project")?, py)?;
    let path = text_at(&project, "path")?;
    // An answer given about an entry before it was replaced is about the same licence.
    let mut ids = vec![eid.clone()];
    for id in call(py, REGISTRY, "formerly", (&eid,))?.try_iter()? {
        ids.push(id?);
    }
    let used = dict_at(&dict_at(doc, "setup")?, "licence_use")?;
    for id in &ids {
        if let Some(got) = used.get_item(id)?.filter(|g| as_dict(g).is_some()) {
            return Ok(Some(got));
        }
    }
    if path.is_empty() {
        return Ok(None);
    }
    for id in &ids {
        let kept = call(
            py,
            "harness.haskap_agents.licence_memory",
            "remembered",
            (&path, id),
        )?;
        if !kept.is_none() {
            let out = dict_of(kept)?.copy()?;
            out.set_item("remembered", true)?;
            return Ok(Some(out.into_any()));
        }
    }
    Ok(None)
}

// An entry of a plan whose licence limits its use, and the person's answer about it.
struct Limited<'py> {
    id: Text,
    m: Any<'py>,
    got: Option<Dict<'py>>,
}

fn limited<'py>(doc: &Dict<'py>, steps: Any<'py>) -> PyResult<Vec<Limited<'py>>> {
    let py = doc.py();
    let mut out = Vec::new();
    for id in licence_entries(py, steps)? {
        let Some(m) = manifest(py, &id)? else {
            continue;
        };
        if !call(py, AREAS, "question", (&m,))?.is_truthy()? {
            continue;
        }
        let got = call(
            py,
            PLANNER,
            "licence_answer",
            (doc, id.clone().into_pyobject(py)?),
        )?;
        let got = if got.is_none() {
            None
        } else {
            Some(dict_of(got)?)
        };
        out.push(Limited { id, m, got });
    }
    Ok(out)
}

// Returns: ``str(held.get(key))``.
fn told(held: &Dict<'_>, key: &str) -> PyResult<Text> {
    held.get_item(key)?
        .map_or(Ok("None".into()), |v| string(&v))
}

// Returns: Why the plan ``steps`` of conversation ``doc`` may not be used as it is, for its entries' licences
//   (harness.haskap_agents.planner.licence_problems).
#[pyfunction]
fn licence_problems(doc: &Dict<'_>, steps: Any<'_>) -> PyResult<Vec<Text>> {
    let py = doc.py();
    let mut out = Vec::new();
    for Limited { id, m, got } in limited(doc, steps)? {
        if got
            .as_ref()
            .is_some_and(|g| allowed(g.get_item("answer").ok().flatten().as_ref()))
        {
            continue;
        }
        let none = PyString::new(py, "").into_any();
        let other = match free_alternative(&m, &none)? {
            Some(x) => Some(named(&x, "id")?),
            None => None,
        };
        let Some(got) = got else {
            let offer = other.map_or_else(Text::default, |x| {
                say!(" and offers ", x, ", the free alternative")
            });
            out.push(say!(
                id,
                " is ",
                terms(&m)?.0.first_letter(false),
                ": ask the person first, with ask_questions and a question {\"sets\": \"licence\", \"entry\": \"",
                id,
                "\"} (Haskap words it",
                offer,
                ")"
            ));
            continue;
        };
        let label = told(&got, "label")?;
        let mut why = if on(&got, "other")? {
            say!(
                "the person answered \"",
                label,
                "\" about ",
                id,
                ", which does not say its licence allows this work"
            )
        } else {
            say!("the person said \"", label, "\" about ", id)
        };
        why.push(say!(", so the plan may not use ", id, "."));
        if let Some(x) = other {
            why.push(say!(" Use ", x, " instead, or another entry."));
        }
        out.push(why.cut_end('.'));
    }
    Ok(out)
}

// Returns: Why the person cannot start the plan of conversation view ``v`` for its entries' licences, in the person's
//   words (harness.haskap_agents.planner.licence_blockers).
#[pyfunction]
fn licence_blockers(v: &Dict<'_>) -> PyResult<Vec<Text>> {
    let py = v.py();
    let plan = v
        .get_item("plan")?
        .unwrap_or_else(|| py.None().into_bound(py));
    let mut out = Vec::new();
    for Limited { m, got, .. } in limited(v, plan)? {
        if got
            .as_ref()
            .is_some_and(|g| allowed(g.get_item("answer").ok().flatten().as_ref()))
        {
            continue;
        }
        let whose = named(&call(py, AREAS, "limiting", (&m,))?, "name")?;
        let said = say!(whose, "'s licence: ", terms(&m)?.0.lower(py)?);
        out.push(match got {
            None => say!(
                said,
                ". Haskap has not asked whether this work is within it: ask Haskap to check."
            ),
            Some(got) => say!(
                said,
                ", and you said \"",
                told(&got, "label")?,
                "\". Ask Haskap for a plan without it."
            ),
        });
    }
    Ok(out)
}

// Returns: The entries of the plan of conversation view ``v`` whose licence check is satisfied by an answer remembered
//   for its project (harness.haskap_agents.planner.licence_remembered).
#[pyfunction]
fn licence_remembered<'py>(v: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = v.py();
    let project = or_empty(v.get_item("project")?, py)?;
    let name = project_name(project.as_any())?;
    if name.is_empty() {
        return Ok(Vec::new());
    }
    let plan = v
        .get_item("plan")?
        .unwrap_or_else(|| py.None().into_bound(py));
    let mut out = Vec::new();
    for Limited { id, m, got } in limited(v, plan)? {
        let Some(got) = got else { continue };
        let answer = got.get_item("answer")?;
        if on(&got, "remembered")? && allowed(answer.as_ref()) {
            out.push(dict!(py, {
                "entry" => id, "name" => m.getattr("name")?, "project" => &name, "path" => text_at(&project, "path")?,
                "label" => text_at(&got, "label")?, "answer" => answer,
            }));
        }
    }
    Ok(out)
}

// ------------------------------------------------------------------ keys and installs

// Returns: What the keys saved for runs are called, whose they are and what they are for, for Haskap's turn; "" for none
//   (harness.haskap_agents.planner.run_keys_note).
#[pyfunction]
fn keys_note(keys: Vec<Dict<'_>>) -> PyResult<Text> {
    if keys.is_empty() {
        return Ok(Text::default());
    }
    let mut all = Vec::new();
    for k in &keys {
        let mut one = say!(
            word(k, "name")?,
            " (",
            join(", ", &at(k, "hosts")?.extract::<Vec<Text>>()?)
        );
        if at(k, "ai")?.is_truthy()? {
            one.push(", an AI provider's");
        }
        if let Some(about) = some(k, "about")? {
            one.push(say!(
                "; the person says it is for: \"",
                string(&about)?,
                "\""
            ));
        }
        one.push(")");
        all.push(one);
    }
    Ok(say!(
        "[Keys for runs] The person saved these keys for runs: ",
        join("; ", &all),
        ". You never see their values. A run is given only the ones the person ticks at its Start, as lines of the \
         .env file in its working folder; a step whose code needs one reads it from there by its name, so name it in \
         that step's task, and keep to what the person said each key is for. Before a plan uses a key that says nothing \
         of what it is for, and misusing it could cost money or touch real data (a payment, cloud, email or AI \
         provider's key), ask once with ask_questions and a question {\"sets\": \"key_use\", \"key\": \"<its name>\"} \
         (Haskap words it); the answer is kept with the key.\n\n"
    ))
}

fn key_asked<'py>(name: &Any<'py>) -> PyResult<Asked<'py>> {
    let py = name.py();
    let all = call(py, "harness.runtime.run_keys", "listing", ())?;
    let mut key = None;
    for k in dicts(Some(all))? {
        if at(&k, "name")?.eq(name)? {
            key = Some(k);
            break;
        }
    }
    let Some(k) = key else {
        return Ok(Err(say!(
            "a key question names a saved key for runs ('key'), not ",
            repr(name)?
        )));
    };
    let name_ = string(name)?;
    let about = at(&k, "about")?;
    if about.is_truthy()? {
        return Ok(Err(say!(
            name_,
            " already says what it is for (\"",
            string(&about)?,
            "\"): there is nothing to ask; keep to it"
        )));
    }
    let hosts: Vec<Text> = at(&k, "hosts")?.extract()?;
    let uses = dict_of(py.import(PLANNER)?.getattr("KEY_USES")?)?;
    let opts = [
        ("It's a test key: use it freely", "test"),
        ("It's a live key: only what the plan says", "live"),
    ]
    .iter()
    .map(|(label, value)| option(py, &(*label).into(), &word(&uses, value)?, &(*value).into()))
    .collect::<PyResult<Vec<_>>>()?;
    let said = say!(
        "What may ",
        name_,
        " (",
        join(", ", &hosts),
        ") be used for?"
    );
    Ok(Ok(
        dict!(py, {"question" => said, "sets" => "key_use", "key" => name, "options" => opts}),
    ))
}

#[pyfunction]
fn key_question<'py>(name: Any<'py>) -> PyResult<(Option<Dict<'py>>, Text)> {
    Ok(pair(key_asked(&name)?))
}

// Saves what the person answered about saved key ``name`` (``a``: a choice's value, or their own words) with the key.
// Returns: What Haskap is told of it.
fn key_answered(name: &Any<'_>, a: &Dict<'_>) -> PyResult<Text> {
    let py = name.py();
    let uses = dict_of(py.import(PLANNER)?.getattr("KEY_USES")?)?;
    let use_of = match a.get_item("value")? {
        Some(v) if !on(a, "other")? => uses.get_item(v)?,
        _ => None,
    };
    let words = match use_of {
        Some(words) => string(&words)?,
        None => word(a, "label")?,
    };
    let name_ = string(name)?;
    match call(
        py,
        "harness.runtime.run_keys",
        "set_about",
        (name, words.clone()),
    ) {
        Ok(_) => Ok(say!(
            name_,
            " is kept as: ",
            words,
            " Keep to that in the plan."
        )),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(say!(
            "What the person said about ",
            name_,
            " was not kept with the key (",
            string(e.value(py).as_any())?,
            "); keep to it in this plan all the same."
        )),
        Err(e) => Err(e),
    }
}

// How the install of a listed entry stands (harness.entries.install_queue.state_of).
struct Install<'py> {
    installed: bool,
    state: Any<'py>,
    // It is queued or under way.
    active: bool,
    // Its size in words, "" where nobody knows it.
    size: Text,
}

impl<'py> Install<'py> {
    fn of(e: &Any<'py>) -> PyResult<Self> {
        let py = e.py();
        let st = dict_of(call(py, QUEUE, "state_of", (e,))?)?;
        let installed = at(&st, "installed")?.is_truthy()?;
        let state = at(&st, "state")?;
        let active = !installed && py.import(QUEUE)?.getattr("ACTIVE")?.contains(&state)?;
        let size = if installed || active {
            Text::default()
        } else {
            text(&at(&dict_of(at(&st, "size")?)?, "words")?)?
        };
        Ok(Install {
            installed,
            state,
            active,
            size,
        })
    }
}

fn install_asked<'py>(entry_id: &Any<'py>) -> PyResult<Asked<'py>> {
    let py = entry_id.py();
    let Some(e) = (match call(py, REGISTRY, "get", (entry_id,)) {
        Ok(e) => (!e.is_none()).then_some(e),
        Err(e) if e.is_instance_of::<PyValueError>(py) => None,
        Err(e) => return Err(e),
    }) else {
        return Ok(Err(say!(
            "an install question names a listed entry ('entry'), not ",
            repr(entry_id)?
        )));
    };
    let st = Install::of(&e)?;
    let (id, name) = (named(&e, "id")?, named(&e.getattr("manifest")?, "name")?);
    if st.installed {
        return Ok(Err(say!(
            id,
            " is installed already: there is nothing to ask"
        )));
    }
    if st.active {
        return Ok(Err(say!(
            id,
            " is being installed already (",
            string(&st.state)?,
            "): there is nothing to ask; the plan's Start waits for it"
        )));
    }
    let known = !st.size.is_empty();
    let size = if known {
        st.size.clone()
    } else {
        "its size is not known".into()
    };
    let here = if known {
        say!(" (", st.size, ")")
    } else {
        Text::default()
    };
    let opts = [
        option(
            py,
            &"Install it".into(),
            &say!(
                "Haskap installs ",
                name,
                " now, exactly as pinned",
                here,
                ", and proposes the plan once it is installed."
            ),
            &INSTALL_IT.into(),
        )?,
        option(
            py,
            &"Plan with what's installed".into(),
            &say!("Haskap plans again without ", name, "."),
            &"without".into(),
        )?,
    ];
    let said = say!(name, " isn't installed yet (", size, "). Install it?");
    Ok(Ok(dict!(py, {
        "question" => said, "sets" => "install", "entry" => id, "options" => opts.to_vec(),
    })))
}

#[pyfunction]
fn install_question<'py>(entry_id: Any<'py>) -> PyResult<(Option<Dict<'py>>, Text)> {
    Ok(pair(install_asked(&entry_id)?))
}

// Returns: Why the plan ``steps`` of conversation ``doc`` may not be used as it is, for the entries not installed here
//   (harness.haskap_agents.planner.install_problems).
#[pyfunction]
fn install_problems(doc: &Dict<'_>, steps: Vec<Dict<'_>>) -> PyResult<Vec<Text>> {
    let py = doc.py();
    let answers = dict_at(&dict_at(doc, "setup")?, "install_choice")?;
    let mut ids: IndexSet<Text> = IndexSet::new();
    for s in &steps {
        ids.insert(text_at(s, "entry")?);
    }
    let mut out = Vec::new();
    for id in ids {
        let Some(e) = entry(py, &id)? else { continue };
        let st = Install::of(&e)?;
        if st.installed || st.active {
            continue;
        }
        let Some(got) = there_dict(&answers, &id)? else {
            let size = if st.size.is_empty() {
                "size not known".into()
            } else {
                st.size
            };
            out.push(say!(
                id,
                " is not installed on this computer (",
                size,
                "): ask the person first, with ask_questions and a question {\"sets\": \"install\", \"entry\": \"",
                id,
                "\"} (Haskap words it), or plan with entries that are installed"
            ));
            continue;
        };
        if got.get_item("answer")?.is_some_and(|a| is(&a, INSTALL_IT)) {
            // Chosen, and its install failed since: the plan's card says so, with Try again.
            continue;
        }
        let label = told(&got, "label")?;
        let said = if on(&got, "other")? {
            say!(
                "the person answered \"",
                label,
                "\" about installing ",
                id,
                ", which does not say to install it"
            )
        } else {
            say!("the person chose \"", label, "\"")
        };
        out.push(say!(
            said,
            ", so the plan may not use ",
            id,
            ": plan with entries that are installed (list_entries says which)"
        ));
    }
    Ok(out)
}

fn there_dict<'py>(held: &Dict<'py>, key: &Text) -> PyResult<Option<Dict<'py>>> {
    let found = held.get_item(key)?.filter(|v| !v.is_none());
    found.map(dict_of).transpose()
}

// ------------------------------------------------------------------ the survey

// The survey ask_questions gives: the questions as it keeps them, or why they are not asked.
type Survey<'py> = Result<Vec<Dict<'py>>, Text>;

// Returns: The questions ``raw`` of conversation ``doc`` as its survey keeps them (harness.haskap_agents.planner.Planner
//   .ask), those Haskap words itself worded; ``open`` whether the person has a project open.
fn survey<'py>(doc: &Dict<'py>, raw: &Any<'py>, open: bool) -> PyResult<Survey<'py>> {
    let py = doc.py();
    let mut out = Vec::new();
    let raw = match raw.cast::<PyList>() {
        Ok(raw) => raw.clone(),
        Err(_) => PyList::empty(py),
    };
    let sets_all: Vec<Text> = py
        .import("harness.haskap_agents.tools")?
        .getattr("SETS")?
        .extract()?;
    let project = doc
        .get_item("project")?
        .unwrap_or_else(|| py.None().into_bound(py));
    for (k, q) in raw.iter().enumerate() {
        let Some(q) = as_dict(&q) else { continue };
        let k = k + 1;
        macro_rules! no {
            ($($part:expr),* $(,)?) => { return Ok(Err(say!("Question ", k.to_string(), $($part),*))) };
        }
        let mut opts = Vec::new();
        for o in items_at(&q, "options")?.iter().filter_map(as_dict) {
            opts.push([
                text_at(&o, "label")?.trimmed(),
                text_at(&o, "detail")?.trimmed(),
                text_at(&o, "value")?.trimmed(),
            ]);
        }
        let said = text_at(&q, "question")?.trimmed();
        let mut sets = text_at(&q, "sets")?;
        if sets.is_empty() {
            sets = "other".into();
        }
        let given = |key: &str| -> PyResult<Any<'py>> {
            Ok(text_at(&q, key)?.into_pyobject(py)?.into_any())
        };
        let own = match sets.plain() {
            Some("licence") => {
                // Haskap writes a licence question itself, so it always names the entry and what its licence allows,
                // with the free alternative when there is one.
                let id = given("entry")?;
                let had = if id.is_truthy()? {
                    call(py, PLANNER, "licence_answer", (doc, &id))?
                } else {
                    py.None().into_bound(py)
                };
                if let Some(had) = as_dict(&had)
                    && on(&had, "remembered")?
                    && allowed(had.get_item("answer")?.as_ref())
                {
                    // The person asked Haskap to remember their answer for this project: it is not asked again (the
                    // plan card's Forget makes it ask again).
                    no!(
                        ": the person already said \"",
                        told(&had, "label")?,
                        "\" about ",
                        string(&id)?,
                        " for this project and asked Haskap to remember it. Do not ask again: it counts as their \
                         answer here."
                    );
                }
                Some(licence_asked(&id, &given("alternative")?, &project)?)
            }
            Some("install") => Some(install_asked(&given("entry")?)?),
            Some("key_use") => Some(key_asked(&given("key")?)?),
            _ => None,
        };
        if let Some(own) = own {
            match own {
                Ok(question) => {
                    let row = dict!(py, {"n" => k});
                    row.update(question.as_mapping())?;
                    out.push(row);
                }
                Err(why) => no!(": ", why),
            }
            continue;
        }
        if !said.is_empty() && opts.len() == 1 && !opts[0][0].is_empty() {
            // A question with one choice decides nothing: leave it out (the planner asked where it runs with this PC
            // as the only machine).
            no!(
                " has only one option (",
                opts[0][0],
                "), so there is nothing to choose: leave it out and ask the others."
            );
        }
        if said.is_empty() || !(2..=6).contains(&opts.len()) || opts.iter().any(|o| o[0].is_empty())
        {
            no!(
                " needs its text and two to six options, each with a label, your recommended one first."
            );
        }
        if !sets_all.contains(&sets) {
            no!(": sets is one of ", join(", ", &sets_all), ".");
        }
        if sets.is("works_on") && open {
            // The open project is what a run works on; a person who wants another says so (propose_task's works_on).
            no!(
                " asks what to work on, but the person has a project open: the run works on it, or on what they said in \
                 words (propose_task's works_on). Leave it out and ask the others, or propose the plan if there are \
                 none."
            );
        }
        if sets.is("max_usd") && !call(py, PLANNER, "_key_billed", ())?.is_truthy()? {
            // A run's spending limit holds only what a pay-per-use key bills; a plan's usage is the plan's own, so with
            // plans alone the question decides nothing.
            no!(
                " asks for a spending limit, but no pay-per-use API key is connected: the person's plans bill nothing \
                 per request, so there is no spending limit to set. Leave it out and ask the others."
            );
        }
        if sets.is("model") || sets.is("second_model") {
            let offered: Vec<Text> = call(py, PLANNER, "_offered", ())?.extract()?;
            let mut lows = Vec::new();
            for o in &opts {
                lows.push(o[2].lower(py)?);
            }
            let mixes = lows.iter().any(|v| v.is(MIX));
            if mixes && (!sets.is("model") || offered.len() < 2) {
                // Mix chooses among the connected models: with one there is nothing to mix.
                no!(
                    ": Mix (value \"mix\") is for the run's model question only, with more than one model connected."
                );
            }
            let mut bad = Vec::new();
            for (o, low) in opts.iter().zip(&lows) {
                let none = sets.is("second_model") && (low.is_empty() || low.is("none"));
                if !offered.is_empty() && !offered.contains(&o[2]) && !low.is(MIX) && !none {
                    bad.push(if o[2].is_empty() { &o[0] } else { &o[2] }.clone());
                }
            }
            if !bad.is_empty() {
                no!(
                    ": ",
                    join(", ", &bad),
                    " is not a model the person has connected. Each option's value is one of: ",
                    join(", ", &offered),
                    "."
                );
            }
        }
        let options = opts
            .iter()
            .map(|[label, detail, value]| option(py, label, detail, value))
            .collect::<PyResult<Vec<_>>>()?;
        out.push(dict!(py, {"n" => k, "question" => said, "sets" => sets, "options" => options}));
    }
    if !(1..=8).contains(&out.len()) {
        return Ok(Err("Ask one to eight questions together.".into()));
    }
    Ok(Ok(out))
}

#[pyfunction]
fn questions<'py>(
    doc: &Dict<'py>,
    raw: Any<'py>,
    open: bool,
) -> PyResult<(Option<Vec<Dict<'py>>>, Text)> {
    Ok(match survey(doc, &raw, open)? {
        Ok(all) => (Some(all), Text::default()),
        Err(why) => (None, why),
    })
}

// Returns: What ``held`` has under ``key``, ``new`` put there first where it has nothing.
fn kept<'py>(held: &Dict<'py>, key: &str, new: Any<'py>) -> PyResult<Any<'py>> {
    if let Some(had) = held.get_item(key)? {
        return Ok(had);
    }
    held.set_item(key, &new)?;
    Ok(new)
}

fn counted(questions: &[Dict<'_>]) -> PyResult<usize> {
    let mut n = 0;
    for q in questions {
        let sets = q.get_item("sets")?;
        n += usize::from(!sets.is_some_and(|s| CHECKED.iter().any(|c| is(&s, c))));
    }
    Ok(n)
}

// Records the survey ``questions`` on conversation ``doc`` (its lock held), asked at ``now``; ``turn`` what this turn did
//   so far, ``most`` the most questions a conversation asks.
// Returns: (what the agent is told, whether it is an error).
#[pyfunction]
fn ask<'py>(
    doc: &Dict<'py>,
    turn: &Dict<'py>,
    questions: Vec<Dict<'py>>,
    most: usize,
    now: Any<'py>,
) -> PyResult<(Text, bool)> {
    let py = doc.py();
    let surveys = kept(doc, "surveys", PyList::empty(py).into_any())?;
    if on(turn, "asked")? {
        return Ok((
            "One set of questions per turn: end your turn now.".into(),
            true,
        ));
    }
    // A licence or install question is a fact Haskap must check, not a clarifying one: it does not count toward the most
    // questions.
    let mut asked = counted(&questions)?;
    let before = dicts(Some(surveys.clone()))?;
    for s in &before {
        asked += counted(&dicts(Some(at(s, "questions")?))?)?;
    }
    if asked > most {
        return Ok((
            say!(
                "You may ask at most ",
                most.to_string(),
                " questions in a conversation. Decide the rest yourself, say so as assumptions, and call propose_task."
            ),
            true,
        ));
    }
    turn.set_item("asked", true)?;
    let n = questions.len();
    let survey = dict!(py, {
        "n" => before.len() + 1, "questions" => questions, "answers" => py.None(), "rejected" => false, "at" => now,
    });
    surveys.call_method1("append", (survey,))?;
    doc.set_item("state", "asking")?;
    let said = format!(
        "Asked {n} question{}. End your turn now; the answers come as the person's next message (or a system line if \
         they reject the questions).",
        if n == 1 { "" } else { "s" }
    );
    Ok((said.into(), false))
}

// ask_question (conversations started before surveys): one multiple-choice question ``a``, recorded on ``doc`` (its lock
//   held). Returns: (what the agent is told, whether it is an error).
#[pyfunction]
fn ask_one<'py>(
    doc: &Dict<'py>,
    turn: &Dict<'py>,
    a: &Dict<'py>,
    most: usize,
    now: Any<'py>,
) -> PyResult<(Text, bool)> {
    let py = doc.py();
    let question = text_at(a, "question")?.trimmed();
    let mut options = Vec::new();
    let mut sound = !question.is_empty();
    let given = a.get_item("options")?;
    if let Some(given) = given.filter(|o| o.is_instance_of::<PyList>()) {
        for o in only_dicts(&given)? {
            let label = text_at(&o, "label")?.trimmed();
            sound &= !label.is_empty();
            options
                .push(dict!(py, {"label" => label, "detail" => text_at(&o, "detail")?.trimmed()}));
        }
    }
    let asked = kept(doc, "questions", PyList::empty(py).into_any())?;
    if on(turn, "asked")? {
        return Ok((
            "One question per turn: end your turn now and wait for the answer.".into(),
            true,
        ));
    }
    let before = asked.len()?;
    if before >= most {
        let said = format!(
            "You have asked {most} questions, the most allowed. Decide the rest yourself, write each as an assumption, \
             and call propose_task."
        );
        return Ok((said.into(), true));
    }
    if !sound || !(2..=5).contains(&options.len()) {
        return Ok((
            "A question needs its text and two to five options, each with a label, your recommended option first."
                .into(),
            true,
        ));
    }
    turn.set_item("asked", true)?;
    let n = before + 1;
    asked.call_method1(
        "append",
        (dict!(py, {
            "n" => n, "question" => question, "options" => options, "recommended" => 0,
            "why_recommended" => text_at(a, "why_recommended")?.trimmed(), "answer" => py.None(), "at" => now,
        }),),
    )?;
    doc.set_item("state", "asking")?;
    let said = format!(
        "Asked (question {n} of at most {most}). End your turn now; the person's answer comes as their next message."
    );
    Ok((said.into(), false))
}

// Returns: The person's ``answers`` to ``questions``, as the survey keeps them (harness.haskap_agents.planner
//   .answer_survey). Errors: AgentError for one that is no answer.
#[pyfunction]
fn answers_of<'py>(questions: Vec<Dict<'py>>, answers: Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = answers.py();
    let answers = answers.cast::<PyList>().ok();
    let Some(answers) = answers.filter(|a| a.len() == questions.len()) else {
        return Err(refused(&format!(
            "answer each of the {} questions",
            questions.len()
        )));
    };
    let mut got = Vec::new();
    for (q, a) in questions.iter().zip(answers.iter()) {
        let a = or_empty(Some(a), py)?;
        let choice = a
            .get_item("choice")?
            .filter(|c| c.is_instance_of::<PyInt>() && !c.is_instance_of::<PyBool>());
        let options = at(q, "options")?;
        let chosen = choice
            .and_then(|c| c.extract::<usize>().ok())
            .filter(|c| options.len().is_ok_and(|n| *c < n));
        if let Some(choice) = chosen {
            let o = dict_of(options.get_item(choice)?)?;
            let label = at(&o, "label")?;
            let value = some(&o, "value")?.unwrap_or_else(|| label.clone());
            let row = dict!(py, {"label" => label, "value" => value, "choice" => choice});
            if on(&o, "remember")? {
                row.set_item("remember", true)?;
            }
            got.push(row);
            continue;
        }
        let own = text_at(&a, "other")?.trimmed();
        if own.is_empty() {
            let why = say!("question ", word(q, "n")?, " has no answer");
            return Err(refused(&why.seen()));
        }
        let own = first(&own, 500);
        got.push(dict!(py, {"label" => &own, "value" => &own, "other" => true}));
    }
    Ok(got)
}

// Keeps answer ``a`` (a yes answer of a licence question, chosen with "remember") about ``entry`` for the project of
//   conversation ``doc``. Returns: Whether it was kept (never one that is not a yes, or with no project).
fn remember(doc: &Dict<'_>, entry: &Any<'_>, a: &Dict<'_>) -> PyResult<bool> {
    let py = doc.py();
    let project = or_empty(doc.get_item("project")?, py)?;
    let value = a.get_item("value")?;
    if on(a, "other")? || !allowed(value.as_ref()) || !on(&project, "path")? {
        return Ok(false);
    }
    let kept = call(
        py,
        "harness.haskap_agents.licence_memory",
        "remember",
        (word(&project, "path")?, entry, value, at(a, "label")?),
    );
    match kept {
        Ok(kept) => kept.is_truthy(),
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(false),
        Err(e) => Err(e),
    }
}

// Keeps the person's answers ``got`` to ``questions`` in the setup of conversation ``doc`` (its lock held).
#[pyfunction]
fn keep_answers<'py>(
    doc: &Dict<'py>,
    questions: Vec<Dict<'py>>,
    got: Vec<Dict<'py>>,
) -> PyResult<()> {
    let py = doc.py();
    let setup = dict_of(kept(doc, "setup", PyDict::new(py).into_any())?)?;
    for (q, a) in questions.iter().zip(&got) {
        let sets = text_at(q, "sets")?;
        let (value, label, other) = (at(a, "value")?, at(a, "label")?, on(a, "other")?);
        match sets.plain() {
            Some("licence") => {
                // The person's answer about an entry whose licence limits its use: kept by the entry (the latest answer
                // counts), read by propose_task and the plan's Start. "Yes, and remember for <project>" is kept for the
                // project too (only a yes answer ever is): its later conversations are not asked again.
                let entry = at(q, "entry")?;
                let held = on(a, "remember")? && remember(doc, &entry, a)?;
                let row = dict!(py, {"answer" => value, "label" => label, "other" => other});
                if held {
                    row.set_item("remembered", true)?;
                }
                kept(&setup, "licence_use", PyDict::new(py).into_any())?.set_item(entry, row)?;
            }
            // (What a saved key is for: kept with the key, so it is asked once.)
            Some("key_use") => {}
            Some("install") => {
                // Whether to install an entry not installed here: kept by the entry (the latest answer counts), read by
                // propose_task.
                let answer = if other {
                    PyString::new(py, "other").into_any()
                } else {
                    value
                };
                let row = dict!(py, {"answer" => answer, "label" => label, "other" => other});
                kept(&setup, "install_choice", PyDict::new(py).into_any())?
                    .set_item(at(q, "entry")?, row)?;
            }
            _ => {
                let key = if sets.is_empty() {
                    "other".into()
                } else {
                    sets
                };
                call(
                    py,
                    PLANNER,
                    "_set",
                    (&setup, key, value, at(q, "question")?, label),
                )?;
            }
        }
    }
    Ok(())
}

// Returns: What Haskap's turn on the answers ``got`` to ``questions`` is told beyond them, of question ``at``: a line, or
//   the entry whose install the person chose.
#[pyfunction]
fn answered<'py>(q: &Dict<'py>, a: &Dict<'py>) -> PyResult<(Text, Option<Any<'py>>)> {
    let sets = text_at(q, "sets")?;
    if sets.is("key_use") {
        return Ok((key_answered(&at(q, "key")?, a)?, None));
    }
    if !sets.is("install") || on(a, "other")? {
        return Ok((Text::default(), None));
    }
    let entry = at(q, "entry")?;
    let value = there(a, "value")?;
    if value.as_ref().is_some_and(|v| is(v, INSTALL_IT)) {
        return Ok((Text::default(), Some(entry)));
    }
    if value.is_some_and(|v| is(&v, "without")) {
        return Ok((
            say!(
                "Plan again without ",
                string(&entry)?,
                ", with entries that are installed (list_entries says which)."
            ),
            None,
        ));
    }
    Ok((Text::default(), None))
}

// Returns: The answers ``got`` to ``questions`` as Haskap's turn is given them, with ``notes`` after them.
#[pyfunction]
fn answers_told(questions: Vec<Dict<'_>>, got: Vec<Dict<'_>>, notes: Vec<Text>) -> PyResult<Text> {
    let mut lines = Vec::new();
    for (q, a) in questions.iter().zip(&got) {
        lines.push(say!(
            word(q, "n")?,
            ". ",
            word(q, "question")?,
            " ",
            word(a, "label")?
        ));
    }
    let mut out = say!("The person answered your questions:\n", join("\n", &lines));
    if !notes.is_empty() {
        out.push(say!("\n\n", join("\n", &notes)));
    }
    Ok(out)
}

// What harness/haskap_agents/planner.py calls.
#[pymodule(name = "plan_asks")]
pub mod part {
    #[pymodule_export]
    use super::{
        answered, answers_of, answers_told, ask, ask_one, free_alternative, install_problems,
        install_question, keep_answers, key_question, keys_note, licence_answer, licence_blockers,
        licence_entries, licence_problems, licence_question, licence_remembered, manifest_of,
        project_name, questions,
    };
}
