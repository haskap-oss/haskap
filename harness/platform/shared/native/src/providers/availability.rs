// harness/platform/shared/native/src/providers/availability.rs
// Purpose: Judges whether a model on a connection is Available or Unavailable for a role, and which entry of
//   a chain an agent uses, as harness/providers/availability.py says it. What one question reads (each
//   connection, each model's record, what clients listed) is read once for all its models and roles.
// Used by: harness/providers/availability.py; providers/plans.rs, runtime/recommend.rs.

use std::cell::{OnceCell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyIndexError, PyKeyError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::catalog::capabilities::{Figures, Table, lists};
use crate::data::{
    Any, Dict, as_dict, attr, call, dict, dict_at, is, items_at, once, quiet, some, string, text,
    text_at,
};
use crate::providers::client_models::Lists;
use crate::providers::plans::Ladder;
use crate::py::{Text, get, joined};
use crate::said::{Said, kept, of_text};

const PYTHON: &str = "harness.providers.availability";
const ENFORCEMENT: &str = "harness.catalog.enforcement";
const CAPABILITIES: &str = "harness.catalog.capabilities";
const ACCOUNTS: &str = "harness.providers.accounts";
const CLAUDE: &str = "harness.subscription.claude_runtime";
const PROFILES: &str = "harness.runtime.agent_profiles";
pub const SUBSCRIPTION: &str = "subscription";
const API: &str = "api";

// A choice that cannot work for this role whatever is connected (availability.py INCOMPATIBLE).
const INCOMPATIBLE: [&str; 11] = [
    "capability",
    "route_mismatch",
    "unknown_model",
    "not_offered",
    "credit_billed",
    "restricted",
    "retired",
    "runtime_version",
    "not_in_plan",
    "unsupported",
    "context_limited",
];
// A choice that would work once something is connected or turned on (NEEDS_CONNECTION).
const NEEDS_CONNECTION: [&str; 6] = [
    "not_connected",
    "not_permitted",
    "rejected",
    "expired",
    "not_installed",
    "other_method",
];
// The connections of each billing kind in the order the Model providers page lists them; one not named here
// follows its kind's named ones.
const PICK_ROUTES: [&str; 10] = [
    "claude-code",
    "chatgpt",
    "kimi-code",
    "glm-coding",
    "copilot",
    "antigravity",
    "anthropic",
    "openai",
    "kimi",
    "glm",
];
// A model family as the setup page names it.
const FAMILY_WORDS: [(&str, &str); 6] = [
    ("anthropic", "Anthropic"),
    ("openai", "OpenAI"),
    ("zai", "Z.ai GLM"),
    ("moonshot", "Kimi"),
    ("deepseek", "DeepSeek"),
    ("qwen", "Qwen"),
];

// How deep a page's data may be nested.
const DEEPEST: usize = 900;

// Why a choice is Unavailable: worded only for who reads it.
#[derive(Clone)]
pub enum Why<'py> {
    Nothing,
    // Words as they were given.
    Given(Any<'py>),
    // A sentence of availability.py's SAID, and what fills its places.
    Said(&'static str, Dict<'py>),
    // The first sentence of longer words; the sentence where they are none.
    Short(Any<'py>, &'static str, Dict<'py>),
    // A role that needs what the model does not offer.
    Lacks(Text, Vec<Text>),
}

// Whether a choice can be used: why not, by a word for programs (``kind``) and in words; the usage limit that
// stands (or lets one attempt through) and the window the account has, where they are known.
#[derive(Clone)]
pub struct Verdict<'py> {
    pub available: bool,
    pub kind: &'static str,
    pub why: Why<'py>,
    pub limit: Option<Any<'py>>,
    pub context: Option<Any<'py>>,
}

impl<'py> Verdict<'py> {
    fn no(kind: &'static str, why: Why<'py>) -> Self {
        Verdict {
            available: false,
            kind,
            why,
            limit: None,
            context: None,
        }
    }

    // Returns: It as an availability.of answer: available, state word, kind, reason (only when unavailable),
    //   and limit and context where they apply.
    pub fn data(&self, world: &World<'py>) -> PyResult<Dict<'py>> {
        let py = world.py;
        let reason = world.worded(&self.why)?;
        let out = result(
            py,
            self.available,
            self.kind,
            Some(reason),
            self.limit.clone(),
        )?;
        if let Some(context) = &self.context {
            out.set_item("context", context)?;
        }
        Ok(out)
    }
}

// Returns: An availability.of answer (Verdict::data) of these.
#[pyfunction(name = "_result", signature = (available, kind="", reason=None, limit=None))]
fn result<'py>(
    py: Python<'py>,
    available: bool,
    kind: &str,
    reason: Option<Any<'py>>,
    limit: Option<Any<'py>>,
) -> PyResult<Dict<'py>> {
    let (state, other) = if available {
        ("Available", "available")
    } else {
        ("Unavailable", "unavailable")
    };
    let empty = || "".into_bound_py_any(py);
    let out = dict!(py, {
        "available" => available,
        "state" => state,
        "kind" => if kind.is_empty() { other } else { kind },
        "reason" => reason.filter(|_| !available).map_or_else(empty, Ok)?,
    });
    if let Some(limit) = limit
        && limit.is_truthy()?
    {
        out.set_item("limit", limit)?;
    }
    Ok(out)
}

// One connection: its record (accounts.Route) and what is asked of it for every model.
pub struct Link<'py> {
    pub record: Any<'py>,
    pub adapter: Any<'py>,
    pub state: Text,
}

impl<'py> Link<'py> {
    pub fn name(&self) -> PyResult<Any<'py>> {
        self.adapter.getattr("name")
    }

    fn reason(&self) -> PyResult<Any<'py>> {
        self.record.getattr("reason")
    }
}

// One model on one connection.
struct Place<'py> {
    // Why it cannot be used, whatever for.
    never: Option<Verdict<'py>>,
    link: Option<Rc<Link<'py>>>,
    figures: Option<Figures<'py>>,
    listed: bool,
    caps: Vec<Text>,
    // The verdict once what the role needs is there.
    then: OnceCell<Verdict<'py>>,
}

// What one question reads, each once.
pub struct World<'py> {
    pub py: Python<'py>,
    pub said: Said<'py>,
    // {connection: accounts.Route}
    routes: Option<Any<'py>>,
    adapters: Any<'py>,
    known: OnceCell<Any<'py>>,
    table: OnceCell<Bound<'py, Table>>,
    lists: OnceCell<Option<Bound<'py, Lists>>>,
    claude: OnceCell<Any<'py>>,
    links: RefCell<HashMap<Text, Option<Rc<Link<'py>>>>>,
    infos: RefCell<HashMap<Text, Dict<'py>>>,
    ladders: RefCell<HashMap<Text, Rc<Vec<Ladder>>>>,
    levels: RefCell<HashMap<Text, Text>>,
    runtimes: RefCell<HashMap<Text, Text>>,
    agents: RefCell<HashMap<Text, Option<Any<'py>>>>,
    places: RefCell<HashMap<(Text, Text), Rc<Place<'py>>>>,
}

// Returns: What ``cell`` keeps, made by ``make`` the first time.
fn first<T: Clone>(cell: &OnceCell<T>, make: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    if let Some(had) = cell.get() {
        return Ok(had.clone());
    }
    let made = make()?;
    Ok(cell.get_or_init(|| made).clone())
}

impl<'py> World<'py> {
    // Inputs: routes is accounts.routes()'s answer, None where no connection is asked about.
    pub fn new(py: Python<'py>, routes: Option<Any<'py>>) -> PyResult<Self> {
        Ok(World {
            py,
            said: Said::of(py, PYTHON)?,
            routes,
            adapters: call(py, "harness.providers", "registry", ())?,
            known: OnceCell::new(),
            table: OnceCell::new(),
            lists: OnceCell::new(),
            claude: OnceCell::new(),
            links: RefCell::default(),
            infos: RefCell::default(),
            ladders: RefCell::default(),
            levels: RefCell::default(),
            runtimes: RefCell::default(),
            agents: RefCell::default(),
            places: RefCell::default(),
        })
    }

    // Returns: The adapter (harness.providers.Adapter) of connection ``route``, or None.
    pub fn adapter(&self, route: &Text) -> PyResult<Option<Any<'py>>> {
        some(self.adapters.cast()?, route)
    }

    // Returns: What Haskap records of ``model`` (enforcement.model_info).
    pub fn info(&self, model: &Text) -> PyResult<Dict<'py>> {
        once(&self.infos, model, || {
            Ok(call(self.py, ENFORCEMENT, "model_info", (model,))?.cast_into()?)
        })
    }

    // Returns: The tiers models.yaml records for ``route``'s plans (enforcement.plan_ladders).
    pub fn ladders(&self, route: &Text) -> PyResult<Rc<Vec<Ladder>>> {
        once(&self.ladders, route, || {
            let all =
                call(self.py, ENFORCEMENT, "plan_ladders", (route,))?.cast_into::<PyDict>()?;
            let mut out = Vec::new();
            for (name, tiers) in all {
                let tiers = tiers.extract::<Vec<Text>>()?;
                let low = |t: Text| Ok((t.clone(), t.lower(self.py)?));
                out.push(Ladder {
                    name: string(&name)?,
                    tiers: tiers.into_iter().map(low).collect::<PyResult<_>>()?,
                });
            }
            Ok(Rc::new(out))
        })
    }

    // Returns: Agent ``profile`` (agent_profiles.ProfileDef), or None.
    fn agent(&self, profile: &Text) -> PyResult<Option<Any<'py>>> {
        once(&self.agents, profile, || {
            let known = self.py.import(PROFILES)?.getattr("BY_ID")?;
            let got = known.call_method1("get", (profile,))?;
            Ok(Some(got).filter(|d| !d.is_none()))
        })
    }

    // Returns: What ``profile`` needs of a model, "tool_calls" for one that is not known.
    fn needs(&self, profile: &Text) -> PyResult<Vec<Text>> {
        self.agent(profile)?.map_or_else(
            || Ok(vec!["tool_calls".into()]),
            |d| texts(&d.getattr("needs")?),
        )
    }

    // Returns: {model: what it can do} of every model Haskap knows (enforcement._capability_table).
    pub fn known(&self) -> PyResult<Any<'py>> {
        first(&self.known, || {
            call(self.py, ENFORCEMENT, "_capability_table", ())
        })
    }

    fn table(&self) -> PyResult<Bound<'py, Table>> {
        first(&self.table, || {
            Ok(call(self.py, CAPABILITIES, "_table", ())?.cast_into()?)
        })
    }

    // Returns: The tier the account's plan on ``route`` is recorded with (accounts.plan_level).
    fn level(&self, route: &Text) -> PyResult<Text> {
        once(&self.levels, route, || {
            text(&call(self.py, ACCOUNTS, "plan_level", (route,))?)
        })
    }

    // Returns: Connection ``route`` as it stands, or None.
    pub fn link(&self, route: &Text) -> PyResult<Option<Rc<Link<'py>>>> {
        once(&self.links, route, || {
            let Some(routes) = &self.routes else {
                return Ok(None);
            };
            let record = routes.call_method1("get", (route,))?;
            if record.is_none() {
                return Ok(None);
            }
            Ok(Some(Rc::new(Link {
                adapter: record.getattr("adapter")?,
                state: string(&record.getattr("state")?)?,
                record,
            })))
        })
    }

    // ---------------------------------------------------------------- the words

    // Returns: ``why`` in words.
    pub fn worded(&self, why: &Why<'py>) -> PyResult<Any<'py>> {
        match why {
            Why::Nothing => "".into_bound_py_any(self.py),
            Why::Given(words) => Ok(words.clone()),
            Why::Said(key, values) => self.said.kept(key, values.clone()),
            Why::Short(words, key, values) => match short(words)? {
                Some(words) => Ok(words),
                None => self.said.kept(key, values.clone()),
            },
            Why::Lacks(profile, lacking) => self.lacks(profile, lacking),
        }
    }

    // Returns: The sentence ``key``, which has no places.
    fn plain(&self, key: &'static str) -> Why<'py> {
        Why::Said(key, PyDict::new(self.py))
    }

    // Returns: Why a model cannot take a role: the role's name, what it needs, and that this model does not
    //   offer it. Only said where a role is chosen.
    fn lacks(&self, profile: &Text, lacking: &[Text]) -> PyResult<Any<'py>> {
        let py = self.py;
        let words = py.import(PYTHON)?.getattr("WORDS_SAID")?.cast_into()?;
        let word = |c: &Text| match some(&words, c)? {
            Some(said) => Ok(said),
            None => c.into_bound_py_any(py),
        };
        let mut what = word(&lacking[0])?;
        for more in &lacking[1..] {
            let both = dict!(py, {"a" => what, "b" => word(more)?});
            what = self.said.saying("and", both)?.into_any();
        }
        let many = lacking.len() > 1 || lacking[0].is("tool_calls");
        let values = PyDict::new(py);
        let key = match (self.agent(profile)?, many) {
            (None, true) => "role_needs_them",
            (None, false) => "role_needs_it",
            (Some(d), many) => {
                values.set_item("role", d.getattr("name")?)?;
                if many {
                    "agent_needs_them"
                } else {
                    "agent_needs_it"
                }
            }
        };
        values.set_item("what", what)?;
        self.said.kept(key, values)
    }

    // ---------------------------------------------------------------- one choice

    // Returns: What the catalogue's documented facts say against ``model`` on ``route``: ``retired`` (the
    //   provider retires it on this connection, or ``*`` everywhere, from that UTC day; an unreadable day counts
    //   as retired) or ``runtime_version`` (the oldest runtime the provider documents for it is newer than the
    //   pinned one).
    fn catalogue_refusal(
        &self,
        route: &Text,
        model: &Text,
        today: Option<Any<'py>>,
    ) -> PyResult<Option<Verdict<'py>>> {
        let (py, info) = (self.py, self.info(model)?);
        let table = |key: &str| -> PyResult<Dict<'py>> {
            let had = info.get_item(key)?.and_then(|v| as_dict(&v));
            Ok(had.unwrap_or_else(|| PyDict::new(py)))
        };
        let retired = table("retired")?;
        let day = some(&retired, route)?.map_or_else(|| some(&retired, "*"), |d| Ok(Some(d)))?;
        if let Some(day) = day {
            let day = string(&day)?;
            let dates = py.import("datetime")?;
            let date = dates
                .getattr("date")?
                .call_method1("fromisoformat", (&day,));
            let date = match date {
                Ok(date) => Some(date),
                Err(e) if e.is_instance_of::<PyValueError>(py) => None,
                Err(e) => return Err(e),
            };
            // (The provider's day, in UTC: retired from the start of that day. A retirement without a readable
            // day: retired.)
            let gone = match &date {
                None => true,
                Some(date) => {
                    let today = match today {
                        Some(today) => today,
                        None => dates
                            .getattr("datetime")?
                            .call_method1("now", (dates.getattr("UTC")?,))?
                            .call_method0("date")?,
                    };
                    date.le(today)?
                }
            };
            if gone {
                // (An ISO date as "14 Oct 2026"; unchanged when it is not one.)
                let day = match &date {
                    None => day,
                    Some(date) => joined(&[
                        &string(&date.getattr("day")?)?,
                        &" ",
                        &string(&date.call_method1("strftime", ("%b",))?)?,
                        &" ",
                        &string(&date.getattr("year")?)?,
                    ]),
                };
                let values = dict!(py, {"day" => day});
                let key = match self.adapter(route)? {
                    Some(a) if !retired.contains("*")? => {
                        values.set_item("name", a.getattr("name")?)?;
                        "retired_from"
                    }
                    _ => "retired",
                };
                return Ok(Some(Verdict::no("retired", Why::Said(key, values))));
            }
        }
        let need = some(&table("runtime_min")?, route)?;
        let have = once(&self.runtimes, route, || {
            text(&call(py, PYTHON, "pinned_runtime", (route,))?)
        })?;
        if let Some(need) = need
            && !have.is_empty()
            && version(&have) < version(&string(&need)?)
        {
            let runtimes = py.import(PYTHON)?.getattr("RUNTIMES")?;
            let name = runtimes.get_item(route)?.get_item(1)?;
            let values = dict!(py, {"name" => name, "need" => need, "have" => have});
            let why = Why::Said("runtime_version", values);
            return Ok(Some(Verdict::no("runtime_version", why)));
        }
        Ok(None)
    }

    // Returns: ``model`` on ``route`` as far as it is the same for every role.
    fn place(&self, route: &Text, model: &Text) -> PyResult<Rc<Place<'py>>> {
        once(&self.places, &(route.clone(), model.clone()), || {
            let mut place = Place {
                never: None,
                link: self.link(route)?,
                figures: None,
                listed: false,
                caps: Vec::new(),
                then: OnceCell::new(),
            };
            place.never = self.never(route, model, &mut place)?;
            Ok(Rc::new(place))
        })
    }

    // Returns: Why ``model`` on ``route`` cannot be used whatever for, or None. Fills ``place``.
    fn never(
        &self,
        route: &Text,
        model: &Text,
        place: &mut Place<'py>,
    ) -> PyResult<Option<Verdict<'py>>> {
        let Some(link) = place.link.clone() else {
            let why = self.plain("no_connection");
            return Ok(Some(Verdict::no("route_mismatch", why)));
        };
        // "unsupported": a connection Haskap no longer supports (none at present): a saved choice of it stays
        // saved, says this, and is never used or replaced. "restricted": the provider's rules do not let Haskap
        // use it (route_policy): never eligible, whatever is connected or saved.
        for state in ["unsupported", "restricted"] {
            if link.state.is(state) {
                return Ok(Some(Verdict::no(state, Why::Given(link.reason()?))));
            }
        }
        if !self.known()?.contains(model)? {
            return Ok(Some(Verdict::no(
                "unknown_model",
                self.plain("unknown_model"),
            )));
        }
        let head = model.halves().map_or_else(Text::default, |(head, _)| head);
        if string(&link.adapter.getattr("serves")?)? == head {
            place.figures = self.figures(route, model)?;
        }
        if place.figures.is_none() {
            let values = dict!(self.py, {"name" => link.name()?});
            let why = Why::Said("not_served", values);
            return Ok(Some(Verdict::no("route_mismatch", why)));
        }
        // A model the connection's own client (or provider) lists for this account is available there: no list
        // of Haskap's second-guesses it (client_models).
        place.listed = match self.lists()? {
            Some(lists) => lists.get().listed(route.clone(), model.clone()),
            None => call(
                self.py,
                "harness.providers.client_models",
                "listed",
                (route, model),
            )?
            .is_truthy()?,
        };
        if !place.listed
            && let Some(no) = self.catalogue_refusal(route, model, None)?
        {
            // What the provider documents for the model on this connection: retired there, or newer than the
            // runtime Haskap pins for it.
            return Ok(Some(no));
        }
        for can in items_at(&self.info(model)?, "caps")? {
            place.caps.push(string(&can)?);
        }
        Ok(None)
    }

    fn lists(&self) -> PyResult<Option<Bound<'py, Lists>>> {
        first(&self.lists, || lists(self.py))
    }

    // Returns: What ``model`` can do on ``route`` (capabilities.capability), None when it is not served there.
    fn figures(&self, route: &Text, model: &Text) -> PyResult<Option<Figures<'py>>> {
        if call(self.py, CAPABILITIES, "route", (route,))?.is_none() {
            return Ok(None);
        }
        let lists = self.lists()?;
        self.table()?
            .get()
            .figures(self.py, route, model, lists.as_ref())
    }

    // Returns: The verdict on ``model`` on ``route`` for a role that ``needs`` these capabilities
    //   (availability.of). ``least``: the window a choice asks for (its ``min_context``).
    pub fn of(
        &self,
        route: &Text,
        model: &Text,
        needs: &[Text],
        profile: &Text,
        least: Option<Any<'py>>,
    ) -> PyResult<Verdict<'py>> {
        let place = self.place(route, model)?;
        if let Some(no) = &place.never {
            return Ok(no.clone());
        }
        let Some(link) = &place.link else {
            return Ok(Verdict::no("route_mismatch", self.plain("no_connection")));
        };
        let lacks = |c: &&Text| !c.is("text") && !place.caps.contains(c);
        let lacking: Vec<Text> = needs.iter().filter(lacks).cloned().collect();
        if !lacking.is_empty() {
            let why = Why::Lacks(profile.clone(), lacking);
            return Ok(Verdict::no("capability", why));
        }
        // The provider's rules do not allow the connection run this way (a mode the capability registry marks
        // not eligible): restricted for this profile, as route_policy refuses it at dispatch.
        if let Some(agent) = self.agent(profile)?
            && let Some(modes) = attr(&link.record, "refused_modes")?
            && let Some(why) = some(&modes.cast_into()?, agent.getattr("mode")?)?
        {
            return Ok(Verdict::no("restricted", Why::Given(why)));
        }
        let then = first(&place.then, || self.then(route, model, link, &place))?;
        let Some(ctx) = then.context.as_ref().filter(|_| then.available) else {
            return Ok(then);
        };
        let Some(want) = least.filter(|w| w.is_instance_of::<PyInt>()) else {
            return Ok(then);
        };
        if !want.gt(ctx)? {
            return Ok(then);
        }
        let k = |n: &Any<'py>| n.floor_div(1024);
        let values = dict!(self.py, {"n" => k(ctx)?, "want" => k(&want)?});
        let by = match &place.figures {
            Some(f) if f.context().1 => f.by()?,
            _ => Text::default(),
        };
        let key = if by.is_empty() {
            "small_plan"
        } else {
            values.set_item("who", by)?;
            "small_reported"
        };
        Ok(Verdict {
            context: Some(ctx.clone()),
            ..Verdict::no("context_limited", Why::Said(key, values))
        })
    }

    // Returns: The verdict once the role's needs are met: the account's plan, its list, its limits, and
    //   whether the connection is usable now.
    fn then(
        &self,
        route: &Text,
        model: &Text,
        link: &Link<'py>,
        place: &Place<'py>,
    ) -> PyResult<Verdict<'py>> {
        let py = self.py;
        if route.is("claude-code")
            && let Some(no) = self.credit_billed(model)?
        {
            return Ok(no);
        }
        let named = || Ok::<_, PyErr>(dict!(py, {"name" => link.name()?}));
        let offered = link.record.getattr("offered")?;
        if !place.listed && !offered.is_none() && !offered.contains(model.id())? {
            return Ok(Verdict::no(
                "not_offered",
                Why::Said("not_offered", named()?),
            ));
        }
        if link.state.is("limited") {
            let why = Why::Short(link.reason()?, "at_limit", PyDict::new(py));
            return Ok(Verdict {
                limit: Some(link.record.getattr("limit")?),
                ..Verdict::no("limited", why)
            });
        }
        if !link.record.getattr("usable")?.is_truthy()? {
            let kind = NEEDS_CONNECTION.into_iter().find(|s| link.state.is(s));
            let why = Why::Short(link.reason()?, "connect", named()?);
            return Ok(Verdict::no(kind.unwrap_or("not_connected"), why));
        }
        // An API key's provider refused this model only (api_limits: a model the account is not given, a rate
        // limit that named it): the key's other models are untouched.
        let limits = attr(&link.record, "model_limits")?;
        let mine = match limits {
            Some(limits) => some(&limits.cast_into()?, model.id())?,
            None => None,
        };
        let mut limit = attr(&link.record, "limit")?;
        if let Some(mine) = mine {
            let mine = mine.cast_into::<PyDict>()?;
            let bare = mine.copy()?;
            if bare.contains("reason")? {
                bare.del_item("reason")?;
            }
            if some(&mine, "limited")?.is_some() {
                let given = some(&mine, "reason")?;
                let told = |key| given.clone().map_or_else(|| self.plain(key), Why::Given);
                let (kind, why) = match mine.get_item("problem")? {
                    // The provider documents this model for some tiers only, and the account's tier is not known:
                    // never assumed entitled. The person chooses the plan on the card (or a metadata read reports
                    // it).
                    Some(p) if is(&p, "tier") => ("tier_unknown", told("choose_plan")),
                    // The account's plan does not include this model: the tier the provider documents for it is
                    // above the account's, or the provider refused it for this account (accounts.plan_limits). A
                    // saved choice of it stays saved, never eligible, until that changes.
                    Some(p) if is(&p, "plan") => ("not_in_plan", told("not_in_plan")),
                    _ => {
                        let words = given.map_or_else(|| "".into_bound_py_any(py), Ok)?;
                        let why = Why::Short(words, "at_limit", PyDict::new(py));
                        ("limited", why)
                    }
                };
                return Ok(Verdict {
                    limit: Some(bare.into_any()),
                    ..Verdict::no(kind, why)
                });
            }
            limit = limit.or(Some(bare.into_any()));
        }
        Ok(Verdict {
            available: true,
            kind: "available",
            why: Why::Nothing,
            limit,
            context: self.account_context(route, model, place)?,
        })
    }

    // Returns: The window this account has for the model: as the connection's own client reported it for the
    //   account, else where the provider documents it by tier (Kimi Code's k3: 256K on Plus, 1M on Pro); a
    //   choice that needs more (``min_context``) cannot use it.
    fn account_context(
        &self,
        route: &Text,
        model: &Text,
        place: &Place<'py>,
    ) -> PyResult<Option<Any<'py>>> {
        if let Some((ctx, true)) = place.figures.as_ref().map(Figures::context) {
            return Ok(ctx.cloned());
        }
        if dict_at(&self.info(model)?, "plan_context")?.contains(route)? {
            return self.plan_context(route, model, &self.level(route)?);
        }
        Ok(None)
    }

    // Returns: Why a Claude model is not used on the subscription: it would be billed to usage credits.
    //   code.claude.com/docs/en/model-config: Fable "can bill to usage credits" by plan and seat, and with -p
    //   "Claude Code bills it without asking"; Max, Ultra and premium seats include it in the plan
    //   (claude_runtime.FABLE_INCLUDED).
    fn credit_billed(&self, model: &Text) -> PyResult<Option<Verdict<'py>>> {
        let py = self.py;
        let tier = first(&self.claude, || call(py, CLAUDE, "_claude_tier", ()))?;
        if !call(py, CLAUDE, "credit_billed", (model, &tier))?.is_truthy()? {
            return Ok(None);
        }
        let plan = if tier.is_truthy()? {
            let title = dict!(py, {"tier" => tier.call_method0("title")?});
            self.said.saying("claude_plan_named", title)?
        } else {
            self.said.saying("claude_plan", PyDict::new(py))?
        };
        let low = text(&tier)?.lower(py)?;
        // (Claude Code reports the plan but not the seat: a premium seat includes Fable, a standard one pays for
        // it with usage credits.)
        let seats = low.contains("team") || low.contains("enterprise");
        let key = if seats { "credits_by_seat" } else { "credits" };
        let why = Why::Said(key, dict!(py, {"plan" => plan}));
        Ok(Some(Verdict::no("credit_billed", why)))
    }

    // Returns: The window ``model`` has on ``route`` for this account (capabilities.window): the client's
    //   report, else its tier's where the provider documents it by tier, else the model's own. None when the
    //   connection does not serve the model.
    pub fn window(&self, route: &Text, model: &Text) -> PyResult<Option<Any<'py>>> {
        let place = self.place(route, model)?;
        let asked;
        let figures = match &place.figures {
            Some(figures) => figures,
            None => {
                asked = self.figures(route, model)?;
                let Some(figures) = &asked else {
                    return Ok(None);
                };
                figures
            }
        };
        let (own, told) = figures.context();
        let tiered = figures
            .plan_context
            .values()
            .iter()
            .any(|s| s.is_instance_of::<PyDict>());
        if tiered && !told {
            // (Unreadable here, a sandbox: the smallest.)
            let level = quiet(self.py, self.level(route))?.unwrap_or_default();
            let ctx = self.plan_context(route, &figures.name, &level)?;
            if let Some(ctx) = ctx
                && ctx.is_truthy()?
            {
                return Ok(Some(ctx));
            }
        }
        Ok(own.cloned())
    }

    // ---------------------------------------------------------------- every choice for a role

    // Returns: Every model on every offered connection for ``profile``, each with its verdict, in the pickers'
    //   order. Connections that are restricted (the provider's rules do not let Haskap use them) or unsupported
    //   are left out: a saved entry on one stays saved, and says why. ``models`` keeps what each connection serves.
    pub fn rows(
        &self,
        profile: &Text,
        models: &RefCell<HashMap<Text, Rc<Vec<Text>>>>,
    ) -> PyResult<Vec<Row<'py>>> {
        let Some(agent) = self.agent(profile)? else {
            return Err(PyKeyError::new_err((profile.clone(),)));
        };
        let needs = texts(&agent.getattr("needs")?)?;
        let mut out = Vec::new();
        let Some(routes) = &self.routes else {
            return Ok(out);
        };
        for record in routes.call_method0("values")?.try_iter()? {
            let record = record?;
            let state = string(&record.getattr("state")?)?;
            if state.is("restricted") || state.is("unsupported") {
                continue;
            }
            let adapter = record.getattr("adapter")?;
            let route = string(&adapter.getattr("id")?)?;
            let billing = string(&adapter.getattr("route")?)?;
            let served = once(models, &route, || {
                let all = call(self.py, PYTHON, "route_models", (&route,))?;
                texts(&all).map(Rc::new)
            })?;
            for model in served.iter() {
                let verdict = self.of(&route, model, &needs, profile, None)?;
                out.push(Row {
                    route: route.clone(),
                    route_name: adapter.getattr("name")?,
                    billing: billing.clone(),
                    model: model.clone(),
                    verdict,
                });
            }
        }
        out.sort_by_key(|row| {
            let v = &row.verdict;
            let never = INCOMPATIBLE.contains(&v.kind);
            rank(&row.route, &row.billing, v.available, never)
        });
        Ok(out)
    }

    // Returns: The name Haskap records for ``model``, or its reference.
    pub fn name(&self, model: &Text) -> PyResult<Any<'py>> {
        match some(&self.info(model)?, "name")? {
            Some(name) => Ok(name),
            None => model.into_bound_py_any(self.py),
        }
    }

    // Returns: The model's catalogue name, or its id: a label, not a dependency.
    fn label_name(&self, model: &Text) -> PyResult<Any<'py>> {
        let known = self.info(model).and_then(|info| some(&info, "name"));
        match quiet(self.py, known)?.flatten() {
            Some(name) => name.str()?.into_bound_py_any(self.py),
            None => model.id().into_bound_py_any(self.py),
        }
    }
}

// A model on a connection, for a picker.
pub struct Row<'py> {
    pub route: Text,
    pub route_name: Any<'py>,
    pub billing: Text,
    pub model: Text,
    pub verdict: Verdict<'py>,
}

type Rank = (bool, bool, bool, usize);

// Returns: A choice's sort key in every model picker: subscription before API, eligible before unavailable,
//   never-workable last, then the connection's place in PICK_ROUTES (the catalogue's order kept by the stable
//   sort).
fn rank(route: &Text, billing: &Text, available: bool, never: bool) -> Rank {
    let at = PICK_ROUTES.iter().position(|r| route.is(r));
    (
        !billing.is(SUBSCRIPTION),
        !available,
        never,
        at.unwrap_or(PICK_ROUTES.len()),
    )
}

// Returns: ``value``'s items, as text.
pub fn texts(value: &Any<'_>) -> PyResult<Vec<Text>> {
    value.try_iter()?.map(|v| string(&v?)).collect()
}

// Returns: A dotted version as numbers (what is no digit dropped), for comparing.
fn version(text: &Text) -> Vec<u128> {
    let parts = text.as_ref().split(|b| *b == b'.');
    let number = |part: &[u8]| {
        let digits = part.iter().filter(|b| b.is_ascii_digit());
        digits.fold(0u128, |n, b| {
            n.saturating_mul(10).saturating_add(u128::from(b - b'0'))
        })
    };
    parts.map(number).collect()
}

#[pyfunction(name = "_version")]
fn version_of<'py>(py: Python<'py>, v: &Any<'py>) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, version(&text(v)?))
}

// Returns: The first sentence of a longer explanation, capitalised and ending with a full stop; None for no
//   words. One kept with its saying (language.kept) keeps it when the first sentence is all of it, or all of it
//   without its closing "{reading}" (accounts.limit_reason), so the page says it in the person's language
//   (language.shown).
fn short<'py>(words: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = words.py();
    let cut = text(words)?.squeezed().before(". ").cut_end('.');
    if cut.is_empty() {
        return Ok(None);
    }
    let out = joined(&[&cut.first_letter(true), &"."]);
    if let Some(say) = of_text(words)?
        && let Some(values) = say.get_item("v")?.and_then(|v| as_dict(&v))
    {
        let mut same = vec![say.clone()];
        if values.contains("reading")? {
            let (less, values) = (say.copy()?, values.copy()?);
            values.set_item("reading", "")?;
            less.set_item("v", values)?;
            same.push(less);
        }
        for say in same {
            let english = PyDict::new(py);
            english.set_item("english", true)?;
            let said = py.import("harness.ui.words")?.getattr("saying_text")?;
            if string(&said.call((&say,), Some(&english))?)?.squeezed() == out {
                return kept(&say).map(Some);
            }
        }
    }
    out.into_bound_py_any(py).map(Some)
}

// Returns: A reason without its pointer to the Model providers page (said on that page). One that has no such
//   pointer is given as it is, with the saying it is kept with (language.kept).
fn here<'py>(words: &Any<'py>) -> PyResult<Any<'py>> {
    let mut out = text(words)?.squeezed();
    for tail in [
        "; connect it again in Settings, Models",
        " in Settings, Models",
    ] {
        out = out.without(tail);
    }
    if words.extract::<Text>().is_ok_and(|w| w == out) {
        return Ok(words.clone());
    }
    out.into_bound_py_any(words.py())
}

// ------------------------------------------------------------------ what Python asks of a choice

// Returns: The choice's {"route", "model"} as text, "" for what it does not say.
fn chosen(selection: &Any<'_>) -> PyResult<(Text, Text)> {
    if !selection.is_truthy()? {
        return Ok(Default::default());
    }
    let of = |key| text(&get(selection, key)?);
    Ok((of("route")?, of("model")?))
}

// Returns: ``rts``, else every connection as it stands now.
fn routes_or_now<'py>(py: Python<'py>, rts: Option<Any<'py>>) -> PyResult<Option<Any<'py>>> {
    rts.map_or_else(|| call(py, ACCOUNTS, "routes", ()), Ok)
        .map(Some)
}

// Whether ``selection`` ({"route", "model", optional "min_context"}) is Available in a role that ``needs`` these
// capabilities (None: what ``profile`` needs), as availability.of answers.
#[pyfunction]
#[pyo3(signature = (selection, needs, profile, rts))]
fn of<'py>(
    py: Python<'py>,
    selection: Any<'py>,
    needs: Option<Any<'py>>,
    profile: &Any<'py>,
    rts: Option<Any<'py>>,
) -> PyResult<Dict<'py>> {
    let world = World::new(py, routes_or_now(py, rts)?)?;
    let profile = text(profile)?;
    let needs = needs.map_or_else(|| world.needs(&profile), |n| texts(&n))?;
    verdict(&world, &selection, &needs, &profile)?.data(&world)
}

fn verdict<'py>(
    world: &World<'py>,
    selection: &Any<'py>,
    needs: &[Text],
    profile: &Text,
) -> PyResult<Verdict<'py>> {
    let (route, model) = chosen(selection)?;
    let least = if selection.is_truthy()? {
        Some(get(selection, "min_context")?)
    } else {
        None
    };
    world.of(&route, &model, needs, profile, least)
}

#[pyfunction]
#[pyo3(signature = (route_id, model, today=None))]
fn catalogue_refusal<'py>(
    py: Python<'py>,
    route_id: Text,
    model: Text,
    today: Option<Any<'py>>,
) -> PyResult<Option<(&'static str, Any<'py>)>> {
    let world = World::new(py, None)?;
    match world.catalogue_refusal(&route_id, &model, today)? {
        None => Ok(None),
        Some(no) => Ok(Some((no.kind, world.worded(&no.why)?))),
    }
}

// Returns: A connection's own Available or Unavailable, as its card says it and as every agent entry on it is
//   judged first: usable now (``ready``), else one short reason. Whether the connection is made is a detail of
//   the card, never this status.
#[pyfunction]
fn connection_status<'py>(py: Python<'py>, route: &Any<'py>) -> PyResult<Dict<'py>> {
    let state = string(&route.getattr("state")?)?;
    if state.is("ready") {
        return result(py, true, "", None, None);
    }
    for kind in ["restricted", "unsupported"] {
        if state.is(kind) {
            return result(py, false, kind, Some(route.getattr("reason")?), None);
        }
    }
    let said = Said::of(py, PYTHON)?;
    let why = if attr(route, "disconnected")?.is_some() {
        said.plain("disconnected")?
    } else if state.is("not_connected") {
        said.plain("not_connected")?
    } else if state.is("not_permitted") {
        said.plain("turned_off")?
    } else {
        match short(&here(&route.getattr("reason")?)?)? {
            Some(why) => why,
            None => said.plain("unavailable")?,
        }
    };
    let mut kinds = NEEDS_CONNECTION.into_iter().chain(["limited"]);
    let kind = kinds.find(|k| state.is(k)).unwrap_or("not_connected");
    result(py, false, kind, Some(why), None)
}

// Returns: Every model on every offered connection for a profile, each with its availability, for the pickers.
#[pyfunction]
#[pyo3(signature = (profile_id, rts=None))]
fn options<'py>(
    py: Python<'py>,
    profile_id: Text,
    rts: Option<Any<'py>>,
) -> PyResult<Vec<Dict<'py>>> {
    let world = World::new(py, routes_or_now(py, rts)?)?;
    let mut out = Vec::new();
    for row in world.rows(&profile_id, &RefCell::default())? {
        let all = dict!(py, {
            "route" => &row.route,
            "model" => &row.model,
            "name" => world.name(&row.model)?,
            "route_name" => row.route_name,
            "route_kind" => &row.billing,
            "kind_label" => kind_word(&row.billing),
            "family" => call(py, "harness.providers", "family_of", (&row.model,))?,
        });
        all.update(row.verdict.data(&world)?.as_mapping())?;
        let never = INCOMPATIBLE.contains(&row.verdict.kind);
        all.set_item("incompatible", never)?;
        out.push(all);
    }
    Ok(out)
}

// Returns: How a connection is billed, as the pages say it.
fn kind_word(billing: &Text) -> Text {
    match billing.plain() {
        Some(SUBSCRIPTION) => "Subscription".into(),
        Some(API) => "API".into(),
        _ => billing.clone(),
    }
}

fn rank_of(world: &World<'_>, choice: &Any<'_>) -> PyResult<Rank> {
    let route = text(&get(choice, "route")?)?;
    let mut billing = text(&get(choice, "route_kind")?)?;
    if billing.is_empty() {
        billing = match world.adapter(&route)? {
            Some(a) => string(&a.getattr("route")?)?,
            None => API.into(),
        };
    }
    let kind = get(choice, "kind")?;
    let never = match choice.contains("incompatible")? {
        true => get(choice, "incompatible")?.is_truthy()?,
        false => INCOMPATIBLE.iter().any(|k| is(&kind, k)),
    };
    let available = get(choice, "available")?.is_truthy()?;
    Ok(rank(&route, &billing, available, never))
}

#[pyfunction]
fn pick_rank(py: Python<'_>, o: &Any<'_>) -> PyResult<Rank> {
    rank_of(&World::new(py, None)?, o)
}

// Returns: ``choices`` in picker order, as a new list.
#[pyfunction]
fn pick_order<'py>(py: Python<'py>, choices: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    let world = World::new(py, None)?;
    let mut ranked = Vec::new();
    for choice in choices.try_iter()? {
        let choice = choice?;
        ranked.push((rank_of(&world, &choice)?, choice));
    }
    ranked.sort_by_key(|(rank, _)| *rank);
    Ok(ranked.into_iter().map(|(_, choice)| choice).collect())
}

// ------------------------------------------------------------------ an agent's status

// One entry of an agent's chain, as the pages and a run's setup judge it.
struct Entry<'py> {
    ok: bool,
    // The rule that refused it, "" when none.
    check: &'static str,
    kind: Text,
    reason: Any<'py>,
    billing: Text,
    family: Any<'py>,
    // Whether a paid backup's approval is still to be asked.
    pending: bool,
    limit: Option<Any<'py>>,
    context: Option<Any<'py>>,
}

impl<'py> Entry<'py> {
    fn refuse(mut self, check: &'static str, kind: &str, reason: Any<'py>) -> Self {
        (self.ok, self.check, self.kind, self.reason) = (false, check, kind.into(), reason);
        self
    }

    fn pending(&self) -> &'static str {
        if self.pending { "spending" } else { "" }
    }
}

// Returns: An entry's model family: the capability registry's for its connection (GLM on the GLM Coding Plan is
//   ``zai``, Kimi Code's aliases ``moonshot``), else what the model's name says.
#[pyfunction]
fn entry_family<'py>(py: Python<'py>, route_id: Text, model: Text) -> PyResult<Any<'py>> {
    if !route_id.is_empty() {
        let family = call(py, CAPABILITIES, "family_of", (route_id,))?;
        if family.is_truthy()? {
            return Ok(family);
        }
    }
    call(py, "harness.review.families", "model_family", (model,))
}

// Judges one entry (``row``: its availability.of answer) at ``index`` of a chain, in the context ``ctx`` (an
// availability.Context).
fn check<'py>(
    world: &World<'py>,
    selection: &Any<'py>,
    index: usize,
    ctx: &Any<'py>,
    row: &Dict<'py>,
) -> PyResult<Entry<'py>> {
    let py = world.py;
    let (route, model) = chosen(selection)?;
    let empty = || "".into_bound_py_any(py);
    let billing = match world.adapter(&route)? {
        Some(a) => string(&a.getattr("route")?)?,
        None => Text::default(),
    };
    let entry = Entry {
        ok: some(row, "available")?.is_some(),
        check: "",
        kind: text_at(row, "kind")?,
        reason: some(row, "reason")?.map_or_else(empty, Ok)?,
        family: entry_family(py, route.clone(), model.clone())?,
        pending: false,
        limit: some(row, "limit")?,
        context: some(row, "context")?,
        billing,
    };
    if !entry.ok {
        let check = if INCOMPATIBLE.iter().any(|k| entry.kind.is(k)) {
            "capability"
        } else if entry.kind.is("not_permitted") {
            "permitted"
        } else {
            "availability"
        };
        return Ok(Entry { check, ..entry });
    }
    let veto = ctx.getattr("veto")?;
    if veto.contains(index)? {
        let why = veto.get_item(index)?.str()?.into_any();
        return Ok(entry.refuse("veto", "refused", why));
    }
    let allowance = ctx.getattr("allowance")?;
    let whence = dict!(py, {"where" => ctx.getattr("where")?});
    let refusal = py.import(PYTHON)?.getattr("spending_refusal")?;
    let why = refusal.call((&route, index, &allowance), Some(&whence))?;
    if why.is_truthy()? {
        return Ok(entry.refuse("spending", "spending", why));
    }
    let pending = entry.billing.is(API) && index > 0 && allowance.is_none();
    let entry = Entry { pending, ..entry };
    if let Some(need) = attr(ctx, "need_tokens")?
        && let Some(window) = world.window(&route, &model)?
        && window.is_truthy()?
        && need.gt(&window)?
    {
        let k = |n: Any<'py>| n.floor_div(1000);
        let values = dict!(py, {"need" => k(need)?, "have" => k(window)?});
        let why = world.said.kept("task_too_large", values)?;
        return Ok(entry.refuse("context", "context_limited", why));
    }
    if entry.family.is_truthy()? && ctx.getattr("avoid_families")?.contains(&entry.family)? {
        let values = dict!(py, {"family" => &entry.family});
        let why = world.said.kept("family_wrote_part", values)?;
        return Ok(entry.refuse("independence", "independence", why));
    }
    Ok(entry)
}

// The one per-entry check, asked before any request by the pages and a run's setup (availability.entry_check).
// Inputs: ``ctx`` is an availability.Context; ``row`` the entry's availability.of answer.
#[pyfunction]
fn entry_check<'py>(
    py: Python<'py>,
    sel: Any<'py>,
    index: usize,
    ctx: Any<'py>,
    row: Dict<'py>,
) -> PyResult<Dict<'py>> {
    let world = World::new(py, None)?;
    let entry = check(&world, &sel, index, &ctx, &row)?;
    let out = dict!(py, {
        "ok" => entry.ok,
        "check" => entry.check,
        "kind" => &entry.kind,
        "reason" => &entry.reason,
        "billing" => &entry.billing,
        "family" => &entry.family,
        "pending" => entry.pending(),
    });
    if let Some(limit) = &entry.limit {
        out.set_item("limit", limit)?;
    }
    if let Some(context) = &entry.context {
        out.set_item("context", context)?;
    }
    Ok(out)
}

// Returns: 'GLM-5.3 · GLM Coding Plan (Subscription)': the model, its connection and, with ``kind_word``, how it
//   is billed.
#[pyfunction]
#[pyo3(signature = (sel, *, kind_word=true))]
fn entry_label<'py>(py: Python<'py>, sel: &Any<'py>, kind_word: bool) -> PyResult<Text> {
    label(&World::new(py, None)?, sel, kind_word)
}

fn label(world: &World<'_>, sel: &Any<'_>, kind: bool) -> PyResult<Text> {
    let (route, model) = chosen(sel)?;
    let model = string(&world.label_name(&model)?)?;
    let Some(adapter) = world.adapter(&route)? else {
        return Ok(joined(&[&model, &" · ", &string(&get(sel, "route")?)?]));
    };
    let name = string(&adapter.getattr("name")?)?;
    let mut out = joined(&[&model, &" · ", &name]);
    if kind {
        let billing = kind_word(&string(&adapter.getattr("route")?)?);
        out = joined(&[&out, &" (", &billing, &")"]);
    }
    Ok(out)
}

// One entry of an agent's chain on the way to its status.
struct Step<'py> {
    route: Text,
    model: Text,
    label: Text,
    data: Dict<'py>,
    entry: Entry<'py>,
}

impl<'py> Step<'py> {
    // Makes the step refused, for ``why``.
    fn independence(&mut self, why: Any<'py>) {
        self.entry.ok = false;
        self.entry.check = "independence";
        self.entry.kind = "independence".into();
        self.entry.reason = why;
    }
}

// Whether an agent can run now and on which entry of its saved chain (availability.agent_status).
#[pyfunction]
#[pyo3(signature = (profile, chain, ctx, rts, rows, needs))]
fn agent_status<'py>(
    py: Python<'py>,
    profile: Text,
    chain: &Any<'py>,
    ctx: Any<'py>,
    rts: Option<Any<'py>>,
    rows: Option<Vec<Dict<'py>>>,
    needs: Option<Any<'py>>,
) -> PyResult<Dict<'py>> {
    let mut entries = Vec::new();
    for entry in crate::data::items(chain)? {
        if let Some(entry) = as_dict(&entry)
            && some(&entry, "model")?.is_some()
        {
            entries.push(entry.into_any());
        }
    }
    let rows = rows.filter(|rows| rows.len() == entries.len());
    let rts = match rows {
        Some(_) => rts,
        None => routes_or_now(py, rts)?,
    };
    let world = World::new(py, rts)?;
    let rows = match rows {
        Some(rows) => rows,
        None => {
            let needs = needs.map_or_else(|| world.needs(&profile), |n| texts(&n))?;
            let judged = entries
                .iter()
                .map(|sel| verdict(&world, sel, &needs, &profile)?.data(&world));
            judged.collect::<PyResult<Vec<_>>>()?
        }
    };
    let mut steps = Vec::new();
    for (i, (sel, row)) in entries.iter().zip(&rows).enumerate() {
        steps.push(step(&world, sel, i, &ctx, row)?);
    }
    // (A custom agent judges as the reviewer profile it runs as.)
    let reviewer = attr(&ctx, "reviewer")?.is_some()
        || call(py, PROFILES, "reviewer_profile", (&profile,))?.is_truthy()?;
    let candidates = ctx.getattr("candidates")?;
    let mut per = Vec::new();
    if reviewer && !candidates.is_none() {
        per = independent(&world, &ctx, &candidates, &mut steps)?;
    }
    let free = |steps: &[Step<'py>]| steps.iter().position(|s| s.entry.ok);
    let index = match per.first() {
        None => free(&steps),
        Some((_, first)) => first.filter(|_| per.iter().all(|(_, at)| at.is_some())),
    };
    let listed = PyList::empty(py);
    for s in &steps {
        s.data.set_item("available", s.entry.ok)?;
        s.data.set_item("kind", &s.entry.kind)?;
        s.data.set_item("reason", &s.entry.reason)?;
        s.data.set_item("check", s.entry.check)?;
        s.data.set_item("pending", s.entry.pending())?;
        if let Some(limit) = &s.entry.limit {
            s.data.set_item("limit", limit)?;
        }
        let state = if s.entry.ok {
            "Available"
        } else {
            "Unavailable"
        };
        s.data.set_item("state", state)?;
        listed.append(&s.data)?;
    }
    let by_candidate = PyList::empty(py);
    for (name, at) in &per {
        by_candidate.append(dict!(py, {"candidate" => name, "index" => at}))?;
    }
    let none = py.None();
    let out = dict!(py, {
        "available" => index.is_some(),
        "state" => if index.is_some() { "Available" } else { "Unavailable" },
        "index" => index,
        "slot" => &none,
        "route" => &none,
        "model" => &none,
        "entries" => listed,
        "note" => "",
        "primary_note" => "",
        "fallback_note" => "",
        "caveat" => "",
        "independence" => "",
        "reason" => "",
        "per_candidate" => by_candidate,
    });
    // (Its sentences are kept as their English with their saying, language.kept: models, a workflow's resolve
    // and the tests read the English; the page says them in the person's language, page_form.)
    if let Some(primary) = steps.first().filter(|s| !s.entry.ok) {
        out.set_item("primary_note", primary_note(&world, primary)?)?;
    }
    if reviewer && candidates.is_none() && !steps.is_empty() {
        out.set_item("independence", world.said.plain("checked_at_start")?)?;
    }
    let Some(index) = index else {
        let why = nothing_usable(&world, &steps, &per)?;
        let words = of_text(&why)?.map_or_else(|| why.clone(), Bound::into_any);
        let summary = dict!(py, {"reason" => words});
        out.set_item("reason", why)?;
        out.set_item("summary", world.said.kept("summary_unavailable", summary)?)?;
        return Ok(out);
    };
    let used = &steps[index];
    out.set_item("slot", slot(index))?;
    out.set_item("route", &used.route)?;
    out.set_item("model", &used.model)?;
    if index > 0 {
        let values = dict!(py, {"n" => index, "label" => &used.label});
        out.set_item("note", world.said.kept("using_backup", values)?)?;
        let note = fallback_note(py, &steps[0].data, &used.data)?;
        out.set_item("fallback_note", note)?;
    }
    if per.iter().any(|(_, at)| *at != per[0].1) {
        let mut all = Vec::new();
        for (name, at) in &per {
            let at = at.unwrap_or_default();
            let values = dict!(py, {"candidate" => name});
            let key = if at == 0 {
                "reviews_on_primary"
            } else {
                values.set_item("n", at)?;
                values.set_item("label", &steps[at].label)?;
                "reviews_on_backup"
            };
            all.push(world.said.saying(key, values)?);
        }
        if let Some(all) = world.all_said(all)? {
            out.set_item("note", kept(&all)?)?;
        }
    }
    let summary = if used.entry.pending {
        let n = dict!(py, {"n" => index});
        out.set_item("caveat", world.said.kept("paid_backup", n.copy()?)?)?;
        world.said.kept("summary_paid_backup", n)?
    } else {
        world.said.plain("summary_available")?
    };
    out.set_item("summary", summary)?;
    Ok(out)
}

fn slot(index: usize) -> String {
    match index {
        0 => "primary".into(),
        n => format!("backup {n}"),
    }
}

// Returns: Entry ``sel`` of a chain, judged, with what a page shows of it.
fn step<'py>(
    world: &World<'py>,
    sel: &Any<'py>,
    index: usize,
    ctx: &Any<'py>,
    row: &Dict<'py>,
) -> PyResult<Step<'py>> {
    let py = world.py;
    let entry = check(world, sel, index, ctx, row)?;
    let (route, model) = chosen(sel)?;
    let route_name = match world.adapter(&route)? {
        Some(a) => a.getattr("name")?,
        None => (&route).into_bound_py_any(py)?,
    };
    let label = label(world, sel, true)?;
    let data = dict!(py, {
        "slot" => slot(index),
        "route" => &route,
        "model" => &model,
        "name" => world.label_name(&model)?,
        "route_name" => route_name,
        "route_kind" => &entry.billing,
        "label" => &label,
    });
    Ok(Step {
        route,
        model,
        label,
        data,
        entry,
    })
}

type PerCandidate<'py> = Vec<(Any<'py>, Option<usize>)>;

// Reviewer independence, where the families that wrote each candidate are known: an entry of such a family is not
// counted for that candidate.
// Returns: Per candidate, the first entry that may review it. Marks the steps that may review none.
fn independent<'py>(
    world: &World<'py>,
    ctx: &Any<'py>,
    candidates: &Any<'py>,
    steps: &mut [Step<'py>],
) -> PyResult<PerCandidate<'py>> {
    let py = world.py;
    let mut wrote = Vec::new();
    for one in candidates.try_iter()? {
        wrote.push(one?.extract::<(Any<'py>, Any<'py>)>()?);
    }
    let mut per = Vec::new();
    for (name, families) in &wrote {
        let mut first = None;
        for (i, s) in steps.iter().enumerate() {
            if s.entry.ok && !families.contains(&s.entry.family)? {
                first = Some(i);
                break;
            }
        }
        per.push((name.clone(), first));
    }
    let named = |family: &Any<'py>| -> PyResult<Any<'py>> {
        let known = FAMILY_WORDS.iter().find(|(id, _)| is(family, id));
        known.map_or_else(
            || Ok(family.clone()),
            |(_, word)| word.into_bound_py_any(py),
        )
    };
    for s in steps.iter_mut().filter(|s| s.entry.ok) {
        let mut all = !wrote.is_empty();
        for (_, families) in &wrote {
            all = all && families.contains(&s.entry.family)?;
        }
        if all {
            let values = dict!(py, {"family" => named(&s.entry.family)?});
            s.independence(world.said.kept("family_wrote_it", values)?);
        }
    }
    if string(&ctx.getattr("where")?)?.is("run") {
        return Ok(per);
    }
    // Before anything is written the builders' families are planned, not authors: said as independence from them,
    // and who reviews instead.
    let authors = ctx.getattr("authors")?;
    let label = ctx.getattr("agent_label")?;
    for i in 0..steps.len() {
        let entry = &steps[i].entry;
        if !entry.kind.is("independence") || entry.check != "independence" {
            continue;
        }
        // The agents that bring this family to a candidate (a helper as much as its lead), each named with it.
        let mut names: Vec<Text> = Vec::new();
        for (name, families) in &wrote {
            if !families.contains(&entry.family)? {
                continue;
            }
            let brought = match authors.call_method1("get", (name,))? {
                known if known.is_truthy()? => known.call_method1("get", (&entry.family,))?,
                none => none,
            };
            let who = if brought.is_truthy()? {
                texts(&brought)?
            } else {
                vec![string(name)?]
            };
            for one in who {
                if !names.contains(&one) {
                    names.push(one);
                }
            }
        }
        let Some((last, most)) = names.split_last() else {
            return Err(PyIndexError::new_err("list index out of range"));
        };
        let one = most.is_empty();
        let who = match most.split_first() {
            None => last.clone(),
            Some((first, more)) => {
                let mut who = first.clone();
                for name in more {
                    who = joined(&[&who, &", ", name]);
                }
                joined(&[&who, &" and ", last])
            }
        };
        let later = (i + 1..steps.len()).find(|j| steps[*j].entry.ok);
        let values = dict!(py, {
            "who" => who,
            "family" => named(&entry.family)?,
            "mine" => slot_of(world, &label, i)?,
        });
        if let Some(later) = later {
            values.set_item("n", later)?;
        }
        let key = match (later.is_some(), one) {
            (true, true) => "shares_backup",
            (true, false) => "share_backup",
            (false, true) => "shares_none",
            (false, false) => "share_none",
        };
        steps[i].entry.reason = world.said.kept(key, values)?;
    }
    Ok(per)
}

// Returns: An entry of an agent's list as a saying ("Builder’s backup 1", "this agent’s primary"): its agent's label
//   (or "this agent") and its slot (0 the primary).
fn slot_of<'py>(world: &World<'py>, label: &Any<'py>, index: usize) -> PyResult<Dict<'py>> {
    let values = PyDict::new(world.py);
    let named = label.is_truthy()?;
    if named {
        values.set_item("agent", label)?;
    }
    if index > 0 {
        values.set_item("n", index)?;
    }
    let key = match (named, index) {
        (true, 0) => "agent_primary",
        (true, _) => "agent_backup",
        (false, 0) => "this_primary",
        (false, _) => "this_backup",
    };
    world.said.saying(key, values)
}

// Returns: Why no entry of a chain can be used.
fn nothing_usable<'py>(
    world: &World<'py>,
    steps: &[Step<'py>],
    per: &PerCandidate<'py>,
) -> PyResult<Any<'py>> {
    let said = &world.said;
    if steps.is_empty() {
        return said.plain("no_model");
    }
    if steps.iter().all(|s| s.entry.kind.is("not_permitted")) {
        return said.plain(if steps.len() > 1 {
            "all_off"
        } else {
            "one_off"
        });
    }
    let lost: Vec<_> = per.iter().filter(|(_, at)| at.is_none()).collect();
    if let Some(((first, _), more)) = lost.split_first() {
        let mut names = string(first)?;
        for (name, _) in more {
            names = joined(&[&names, &" and ", &string(name)?]);
        }
        return said.kept("no_independent", dict!(world.py, {"names" => names}));
    }
    if let [only] = steps {
        return match short(&here(&only.entry.reason)?)? {
            Some(why) => Ok(why),
            None => said.plain("not_now"),
        };
    }
    said.plain("none_now")
}

// Returns: The primary entry's note ("Primary: <label> is unavailable: <why>"), kept with its saying: in the person's
//   language the reason is said whole (its own saying when it has one).
fn primary_note<'py>(world: &World<'py>, primary: &Step<'py>) -> PyResult<Any<'py>> {
    let (py, label) = (world.py, &primary.label);
    if primary.entry.kind.is("not_permitted") {
        return world
            .said
            .kept("primary_off", dict!(py, {"label" => label}));
    }
    let why = here(&primary.entry.reason)?;
    // (The reason as a lower-case clause: "not connected".)
    let whole = string(&why)?.cut_end('.');
    let brief = if whole.is_empty() {
        "unavailable".into()
    } else if begins_with_capitals(&whole) {
        whole
    } else {
        whole.first_letter(false)
    };
    let english = joined(&[&"Primary: ", label, &" is unavailable: ", &brief]);
    let words = match of_text(&why)? {
        Some(say) => say.into_any(),
        None => {
            let plain = why.str()?.call_method0("strip")?;
            if plain.is_truthy()? {
                plain
            } else {
                world
                    .said
                    .saying("unavailable", PyDict::new(py))?
                    .into_any()
            }
        }
    };
    // (The English is worked out from another sentence: what a model or a test reads stays that, and the page says
    // the saying in the person's language, language.shown.)
    let out = call(py, "harness.ui.words", "SaidStr", (english,))?;
    let values = dict!(py, {"label" => label, "why" => words});
    out.setattr("say", world.said.saying("primary_unavailable", values)?)?;
    Ok(out)
}

// Returns: ``text[:2].isupper()``.
fn begins_with_capitals(text: &Text) -> bool {
    let sound = text.plain().unwrap_or("");
    let mut cased = sound.chars().take(2).filter(|c| c.is_alphabetic());
    let mut any = false;
    cased.all(|c| {
        any = any || c.is_uppercase();
        c.is_uppercase() || !c.is_lowercase()
    }) && any
}

// Returns: Why a conversation runs on a backup and on which model, in one plain sentence for the composer:
//   "Claude isn't connected, so this uses GPT-6.1 Sol." ``primary`` and ``used`` are agent_status entries (the first,
//   and the one chosen). Kept as its English with its saying (language.kept).
#[pyfunction]
fn fallback_note<'py>(
    py: Python<'py>,
    primary: &Bound<'py, PyDict>,
    used: &Bound<'py, PyDict>,
) -> PyResult<Any<'py>> {
    let said = Said::of(py, PYTHON)?;
    // The connection's short name in a sentence: "Claude", "ChatGPT", "GLM Coding Plan".
    let route = text_at(primary, "route")?;
    let adapters = call(py, "harness.providers", "registry", ())?.cast_into()?;
    let mut who = match some(&adapters, &route)? {
        Some(a) => string(&a.getattr("name")?)?,
        None => route,
    };
    if let Some(tail) = [" subscription", " plan"].iter().find(|t| who.ends_with(t)) {
        who = Text::part(&who.as_ref()[..who.as_ref().len() - tail.len()]);
    }
    let model = match some(used, "name")? {
        Some(name) => name,
        None => said.saying("a_backup_model", PyDict::new(py))?.into_any(),
    };
    let values = dict!(py, {"who" => who, "model" => model});
    let kind = primary.get_item("kind")?;
    let kind = kind
        .and_then(|k| k.extract::<Text>().ok())
        .unwrap_or_default();
    let key = match kind.plain() {
        Some("not_connected" | "rejected" | "other_method") => "fallback_not_connected",
        Some("expired") => "fallback_expired",
        Some("not_installed") => "fallback_not_installed",
        Some("not_permitted") => "fallback_off",
        Some("limited") => "fallback_limited",
        _ => {
            if let Some(name) = some(primary, "name")? {
                values.set_item("who", name)?;
            }
            "fallback"
        }
    };
    said.kept(key, values)
}

// Returns: ``value`` as the page takes it: each text in it kept with its saying (language.kept) in the person's language
//   (language.shown), in dicts, lists and tuples all the way down; anything else as it is.
#[pyfunction]
fn page_form(value: Any<'_>) -> PyResult<Any<'_>> {
    page_form_at(value, 0)
}

fn page_form_at<'py>(value: Any<'py>, depth: usize) -> PyResult<Any<'py>> {
    let py = value.py();
    if depth > DEEPEST {
        let why = "maximum recursion depth exceeded";
        return Err(PyRecursionError::new_err(why));
    }
    if let Ok(held) = value.cast::<PyDict>() {
        let out = PyDict::new(py);
        for (key, item) in held {
            out.set_item(key, page_form_at(item, depth + 1)?)?;
        }
        return Ok(out.into_any());
    }
    if value.is_instance_of::<PyList>() || value.is_instance_of::<PyTuple>() {
        let out = PyList::empty(py);
        for item in value.try_iter()? {
            out.append(page_form_at(item?, depth + 1)?)?;
        }
        return Ok(out.into_any());
    }
    let plain = value.is_none()
        || value.is_exact_instance_of::<PyString>()
        || value.is_exact_instance_of::<PyBool>()
        || value.is_exact_instance_of::<PyInt>()
        || value.is_exact_instance_of::<PyFloat>();
    if !plain && of_text(&value)?.is_some() {
        return call(py, "harness.runtime.language", "shown", (value,));
    }
    Ok(value)
}

// What harness/providers/availability.py calls.
#[pymodule(name = "availability")]
pub mod part {
    #[pymodule_export]
    use super::{
        agent_status, catalogue_refusal, connection_status, entry_check, entry_family, entry_label,
        fallback_note, of, options, page_form, pick_order, pick_rank, result, version_of,
    };
}
