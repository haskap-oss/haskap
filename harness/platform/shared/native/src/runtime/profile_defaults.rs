// harness/platform/shared/native/src/runtime/profile_defaults.rs
// Purpose: Computes the recommended setup of every agent: a primary and backups for each, by the rules
//   harness/runtime/profile_defaults.py says in its header. Nothing is read of what the setup would change,
//   and nothing is sent.
// Used by: harness/runtime/profile_defaults.py.

use std::collections::{BTreeSet, HashMap};
use std::rc::Rc;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::data::{Any, Dict, as_dict, attr, call, dict, is, some, string, text, text_at};
use crate::providers::availability::{SUBSCRIPTION, World, texts};
use crate::py::{Text, joined};
use crate::runtime::recommend::{
    Allowed, Choice, Choices, LEGACY, Market, Offer, Seat, choice_of, judged, listed, search_line,
};

const ROLES: &str = "harness.runtime.role_setup";
const EVALUATOR: &str = "evaluator";
// Context window in tokens below which a model ranks later where a seat needs a long context.
const LONG_CONTEXT: i64 = 500_000;
// The writers whose families a reviewer's Backup 1 also stays outside.
const CORE_WRITERS: [&str; 2] = ["builder", "documentation"];
// The reviewers whose family the other writers leave free, so the reviewers' family stays one and the writers keep
// every other.
const MAIN_REVIEWERS: [&str; 3] = ["reviewer-security", "reviewer-architecture", EVALUATOR];

const CONNECT_HINT: &str =
    "the ChatGPT plan, the Claude subscription, Kimi Code or the GLM Coding Plan";
const IMAGE_HINT: &str = "the ChatGPT plan, the Claude subscription or Kimi Code";
const PAID_NOTE: &str =
    "paid API: used only if enabled in Settings and the run's spending is approved";
const FAMILY_NAMES: [(&str, &str); 4] = [
    ("anthropic", "Claude"),
    ("openai", "OpenAI"),
    ("moonshot", "Kimi"),
    ("zai", "GLM"),
];
const WORK: [(&str, &str); 11] = [
    ("spec", "planning the task"),
    ("research", "research"),
    ("reviewer-security", "security review"),
    ("reviewer-architecture", "design review"),
    ("evaluator", "independent evaluation"),
    ("builder", "implementation"),
    ("test-engineer", "tests"),
    ("documentation", "documentation"),
    ("coordinator", "summaries"),
    ("browser-acceptance", "browser checks"),
    ("visual-inspector", "visual inspection"),
];

// Per model: the plain sentence its place rests on (shown), the figures it is cited from (shown under the preview's
// Sources, with profile_defaults.py's SOURCES), the sources, and whether the evidence is provisional (vendor-reported
// only, or no accepted Haskap run).
struct Evidence {
    model: &'static str,
    line: &'static str,
    cited: &'static str,
    sources: &'static [&'static str],
    provisional: bool,
}
const EVIDENCE: &[Evidence] = &[
    Evidence {
        model: "anthropic/claude-opus-5-5",
        line: "the strongest of the subscription models for complex work that needs careful judgment",
        cited: "Artificial Analysis index 54 at high effort, the highest among subscription models; Anthropic: for complex work requiring careful judgment",
        sources: &["aa-index", "anthropic-5-5", "claude-usage"],
        provisional: false,
    },
    Evidence {
        model: "anthropic/claude-sonnet-5-5",
        line: "the best at everyday coding and documents, and fast; it has made accepted Haskap builds",
        cited: "best vendor agentic-coding result (Terminal-Bench 4.0 70.6%); accepted Haskap builds",
        sources: &["anthropic-5-5", "claude-usage", "live-evidence", "aa-index"],
        provisional: false,
    },
    Evidence {
        model: "anthropic/claude-haiku-5-5",
        line: "the fastest Claude, for quick mechanical work",
        cited: "about 181 output tokens per second (Artificial Analysis), the fastest listed",
        sources: &["aa-index", "claude-usage"],
        provisional: false,
    },
    Evidence {
        model: "openai/gpt-6.1-sol",
        line: "OpenAI's model for complex coding and agentic work, close to its strongest at a fifth of the plan usage; it has made accepted Haskap plans and reviews",
        cited: "Artificial Analysis index 48-50; 250 plan credits per million output tokens against Astra's 1,250; accepted Haskap plans and reviews",
        sources: &["aa-index", "openai-models", "live-evidence"],
        provisional: false,
    },
    Evidence {
        model: "openai/gpt-6-astra",
        line: "OpenAI's strongest model, at five times GPT-6.1 Sol's plan usage",
        cited: "Artificial Analysis index 50-51; 1,250 plan credits per million output tokens",
        sources: &["aa-index", "openai-models"],
        provisional: false,
    },
    Evidence {
        model: "openai/gpt-6-luna",
        line: "OpenAI's most efficient model for focused tasks",
        cited: "Artificial Analysis index 22 at low effort",
        sources: &["aa-index", "openai-models"],
        provisional: true,
    },
    Evidence {
        model: "glm-coding/glm-5.3",
        line: "strong at agentic coding by Z.ai's own comparison, with its own subscription limit",
        cited: "Artificial Analysis index 45; Z.ai's own comparison: Terminal-Bench 2.1 88.2",
        sources: &["aa-index", "zai-glm-5.3", "glm-plan-usage"],
        provisional: true,
    },
    Evidence {
        model: "glm-coding/glm-5.3-flash",
        line: "the strongest light model here, at a third of GLM-5.3's plan usage",
        cited: "Artificial Analysis index 42; 8 plan credits per output token against GLM-5.3's 24",
        sources: &["aa-index", "glm-plan-usage"],
        provisional: true,
    },
    Evidence {
        model: "kimi-code/k3.1-pro",
        line: "the model Kimi names in place of K3, its flagship until 18 December 2026, with its own subscription limit",
        cited: "no independent result cited yet; K3's: Artificial Analysis index 44 at max effort, and Terminal-Bench 2.1 88.3 in Z.ai's own comparison",
        sources: &["aa-index", "kimi-code-models", "zai-glm-5.3"],
        provisional: true,
    },
    Evidence {
        model: "kimi/kimi-k3",
        line: "Kimi's flagship, another provider for a last resort",
        cited: "Artificial Analysis index 44 at max effort",
        sources: &["aa-index", "kimi-code-models"],
        provisional: true,
    },
];

type Families = BTreeSet<Text>;
type Tiers = Vec<Vec<Text>>;

// ---------------------------------------------------------------- the order

// Returns: The sort key (tier, place in the tier, catalogue order) of an offer in ``tiers``; lower is better. A model
//   in no tier comes after every tier.
fn rank(offer: &Offer, tiers: &Tiers) -> (usize, usize, i64) {
    for (t, tier) in tiers.iter().enumerate() {
        if let Some(at) = tier.iter().position(|m| *m == offer.ranked) {
            return (t, at, offer.order);
        }
    }
    (tiers.len(), 0, offer.order)
}

// Returns: Whether the offer's model is in the first tier.
fn suited(offer: &Offer, tiers: &Tiers) -> bool {
    rank(offer, tiers).0 == 0
}

// Returns: The best choice for a primary among those whose family is not in ``avoid``: a subscription before a paid
//   API, no standing usage limit before one, for a ``long`` task a window of at least LONG_CONTEXT, then rank and the
//   connection.
fn pick<'c, 'py>(
    pool: &'c [Rc<Choice<'py>>],
    tiers: &Tiers,
    avoid: &Families,
    long: bool,
) -> Option<&'c Rc<Choice<'py>>> {
    let free = pool.iter().filter(|c| !avoid.contains(&c.offer.family));
    free.min_by_key(|c| {
        let o = &c.offer;
        let small = long && c.context < LONG_CONTEXT;
        (!o.planned(), c.limit, small, rank(o, tiers), &o.route)
    })
}

// What a chain keeps clear of: families never used, families Backup 1 avoids when it can, and families placed after the
// others.
#[derive(Default)]
struct Clear {
    exclude: Families,
    b1: Families,
    soft: Families,
}

// Builds a seat's chain: the primary and at most ``most`` backups from ``pool`` (the seat's eligible choices).
// Legacy models are used only when the pool holds nothing else. When the primary is a subscription, Backup 1 is the best
// suited subscription choice: another account than the primary's first, then a family outside ``clear.b1``, no standing
// limit, then rank. Further subscription choices follow: an account not in the chain yet (two models on one subscription
// are no new quota), not a ``clear.soft`` family, no standing limit, an account whose last usage reading is not nearly
// used up (unknown is neutral), a model not in the chain yet, a long enough window when needed, then rank. When any paid
// API choice is eligible, one position is kept for it, and paid ones fill whatever positions the subscriptions leave,
// families outside ``clear.soft`` and the subscriptions' own first (a provider-wide outage then still leaves one). A paid primary
// skips the Backup 1 step.
fn chain<'py>(
    primary: &Rc<Choice<'py>>,
    pool: &[Rc<Choice<'py>>],
    tiers: &Tiers,
    clear: &Clear,
    long: bool,
    most: usize,
) -> Choices<'py> {
    let usable = |c: &&Rc<Choice<'py>>| {
        !c.offer.is(&primary.offer) && !clear.exclude.contains(&c.offer.family)
    };
    let mut pool: Choices<'py> = pool.iter().filter(usable).cloned().collect();
    if pool.iter().any(|c| c.offer.order < LEGACY) {
        pool.retain(|c| c.offer.order < LEGACY);
    }
    let (mut plans, mut paid): (Choices<'py>, Choices<'py>) =
        pool.into_iter().partition(|c| c.offer.planned());
    let mut out = vec![primary.clone()];
    // Takes from ``from`` the choice with the least ``key`` for the chain so far, among those ``fits`` lets through.
    fn take<'py, K: Ord>(
        from: &mut Choices<'py>,
        out: &mut Choices<'py>,
        fits: impl Fn(&Offer) -> bool,
        key: impl Fn(&Choice<'py>, &Choices<'py>) -> K,
    ) -> bool {
        let fit = from.iter().enumerate().filter(|(_, c)| fits(&c.offer));
        let Some((at, _)) = fit.min_by_key(|(_, c)| key(c, out)) else {
            return false;
        };
        out.push(from.remove(at));
        true
    }
    let used = |o: &Offer, out: &Choices<'py>| out.iter().any(|c| c.offer.quota() == o.quota());
    let place = |c: &Choice<'py>| (rank(&c.offer, tiers), c.offer.route.clone());
    if primary.offer.planned() {
        take(
            &mut plans,
            &mut out,
            |o| suited(o, tiers),
            |c, out| {
                let near = clear.b1.contains(&c.offer.family);
                (used(&c.offer, out), near, c.limit, place(c))
            },
        );
    }
    let room = most + 1 - usize::from(!paid.is_empty());
    while out.len() < room
        && take(
            &mut plans,
            &mut out,
            |_| true,
            |c, out| {
                let o = &c.offer;
                let again = out.iter().any(|x| x.offer.model == o.model);
                let small = long && c.context < LONG_CONTEXT;
                let near = clear.soft.contains(&o.family);
                (used(o, out), near, c.limit, o.tight, again, small, place(c))
            },
        )
    {}
    // (The families the subscriptions left the chain with: a paid one does not add its own.)
    let had: Families = out.iter().map(|c| c.offer.family.clone()).collect();
    while out.len() < most + 1
        && take(
            &mut paid,
            &mut out,
            |_| true,
            |c, _| {
                let family = &c.offer.family;
                let late = clear.soft.contains(family);
                (late, had.contains(family), c.limit, place(c))
            },
        )
    {}
    out
}

// ---------------------------------------------------------------- the words

// Returns: ``name`` with its first match in ``words``, or None.
fn word(words: &[(&str, &'static str)], name: &Text) -> Option<Text> {
    let found = words.iter().find(|(id, _)| name.is(id));
    found.map(|(_, word)| (*word).into())
}

// Returns: Model families as "A models" or "A, B and C models" ("OpenAI models", never "OpenAI", which reads as the
//   OpenAI API connection); "" for none.
fn family_models<'a>(families: impl IntoIterator<Item = &'a Text>) -> Text {
    let named = families.into_iter().map(|f| {
        word(&FAMILY_NAMES, f).unwrap_or_else(|| {
            if f.is_empty() {
                "unknown".into()
            } else {
                f.clone()
            }
        })
    });
    // (Each family has its own word, so none is left out as said already.)
    let mut out = Text::default();
    let named: Vec<Text> = named.collect();
    for (i, name) in named.iter().enumerate() {
        if i > 0 {
            out.push(if i + 1 == named.len() { " and " } else { ", " });
        }
        out.push(name);
    }
    if !out.is_empty() {
        out.push(" models");
    }
    out
}

// Returns: The names of the supported subscription connections whose family is not in ``families``, as "X" or "one of X,
//   Y or Z", or "a subscription of another model family" when there is none. Reads the adapter registry, not what is
//   connected.
fn others(py: Python<'_>, families: &Families, never: &[Text]) -> PyResult<Text> {
    let mut names: Vec<Text> = Vec::new();
    let all = call(py, "harness.providers", "registry", ())?;
    for a in all.call_method0("values")?.try_iter()? {
        let a = a?;
        if !is(&a.getattr("route")?, SUBSCRIPTION)
            || never.contains(&string(&a.getattr("id")?)?)
            || attr(&a, "unsupported")?.is_some()
        {
            continue;
        }
        let (family, name) = (text(&a.getattr("family")?)?, string(&a.getattr("name")?)?);
        if !family.is_empty() && !families.contains(&family) && !names.contains(&name) {
            names.push(name);
        }
    }
    Ok(match names.len() {
        0 => "a subscription of another model family".into(),
        1 => names.remove(0),
        _ => joined(&[&"one of ", &listed(&names, " or ")]),
    })
}

impl Offer {
    // Returns: The model's name (its catalogue name, else its id) without a trailing " (Kimi Code)" or " (Coding Plan)".
    fn short(&self) -> Text {
        let name = if self.name.is_empty() {
            self.model.id()
        } else {
            self.name.clone()
        };
        for tail in ["(Kimi Code)", "(Coding Plan)"] {
            // (A line end after it is let pass, as "$" does.)
            let end = if name.ends_with("\n") { "\n" } else { "" };
            if !name.ends_with(&format!("{tail}{end}")) {
                continue;
            }
            let bytes = name.as_ref();
            let kept = Text::part(&bytes[..bytes.len() - tail.len() - end.len()]);
            let kept = kept.trimmed_end();
            return joined(&[&kept, &end]);
        }
        name
    }

    // Returns: "<model name> · <connection name>".
    fn label(&self) -> Text {
        joined(&[&self.short(), &" · ", self.place()])
    }

    // Returns: (its sentence, what that is cited from, the sources, whether it is provisional) for a seat of ``tiers``. A
    //   model outside the first tier gets "the best eligible model left for this role" before its sentence and is
    //   provisional, as is one without evidence.
    fn evidence(&self, tiers: &Tiers) -> (Text, &'static str, &'static [&'static str], bool) {
        let known = EVIDENCE.iter().find(|e| self.ranked.is(e.model));
        let (mut line, cited, sources, mut provisional) = match known {
            Some(e) => (e.line.into(), e.cited, e.sources, e.provisional),
            None => (Text::default(), "", &[][..], true),
        };
        if !suited(self, tiers) {
            let left = "the best eligible model left for this role";
            line = if line.is_empty() {
                left.into()
            } else {
                joined(&[&left, &" (", &line, &")"])
            };
            provisional = true;
        }
        (line, cited, sources, provisional)
    }
}

// Returns: "the primary" or "backup 2".
fn spot(at: usize) -> String {
    match at {
        0 => "the primary".into(),
        n => format!("backup {n}"),
    }
}

// Returns: ``left + right`` where ``there``, else "".
fn when(there: bool, parts: &[&dyn AsRef<[u8]>]) -> Text {
    if there {
        joined(parts)
    } else {
        Text::default()
    }
}

// An agent to fill, with what the rules read of its role.
struct Role<'py> {
    seat: Seat<'py>,
    // The models it tries, best first, as local evidence reordered them.
    tiers: Tiers,
    // Whether the task's evidence is of routine or hard work.
    class: Any<'py>,
    demand: Any<'py>,
    // The profile role_setup's tables are read for.
    tiered: Text,
    writer: bool,
    reviewer: bool,
    // Whether the Evaluator judges its work.
    judged: bool,
    // Whether its saved chain stays.
    fixed: bool,
    // Every model on every connection for it, and those it may be given.
    all: Rc<Choices<'py>>,
    open: Choices<'py>,
}

// What the whole setup is asked for.
struct Ask<'py> {
    long: bool,
    allowed: Allowed,
    // The most backups of a chain.
    backups: usize,
    // The local evidence (a model_evidence store), or None.
    evidence: Option<Any<'py>>,
}

impl<'py> Role<'py> {
    // Returns: Whether a paid API could fill it.
    fn api_would(&self, never: &[Text]) -> bool {
        self.all.iter().any(|c| {
            let o = &c.offer;
            c.available
                && o.billing.is("api")
                && !never.contains(&o.route)
                && Allowed::suits(c, &self.seat.needs)
        })
    }

    // Returns: One dict per position of a proposed chain: route, model, label, billing, shared_with (the first earlier
    //   position on the same subscription account, else None), note (paid, the shared usage limit, or "subscription"),
    //   account, reason (why this model here) and confidence (what local evidence there is of it).
    fn positions(&self, ask: &Ask<'py>, chain: &Choices<'py>) -> PyResult<Bound<'py, PyList>> {
        let py = self.class.py();
        let out = PyList::empty(py);
        for (i, choice) in chain.iter().enumerate() {
            let o = &choice.offer;
            let earlier = chain[..i].iter().position(|c| c.offer.quota() == o.quota());
            let shared = earlier.filter(|_| o.planned());
            let note = match shared {
                _ if !o.planned() => PAID_NOTE.into(),
                None => "subscription".into(),
                Some(at) => joined(&[&"shares ", o.place(), &"'s usage limit with ", &spot(at)]),
            };
            let confidence = match &ask.evidence {
                Some(store) => {
                    let stats = py
                        .import("harness.providers.model_evidence")?
                        .getattr("stats")?;
                    let given = (&o.route, &o.model, &self.seat.kind, &self.class);
                    let s = stats.call(given, Some(&dict!(py, {"store" => store, "unknown" => true})))?;
                    dict!(py, {
                        "n" => s.get_item("n")?,
                        "accepted" => s.get_item("good")?,
                        "label" => s.get_item("confidence")?,
                        "line" => s.get_item("line")?,
                    })
                }
                None => dict!(py, {"n" => 0, "accepted" => 0, "label" => "none", "line" => ""}),
            };
            out.append(dict!(py, {
                "route" => &o.route,
                "model" => &o.model,
                "label" => o.label(),
                "billing" => &o.billing,
                "shared_with" => shared,
                "note" => note,
                "account" => o.quota(),
                "reason" => self.position(i, o, shared),
                "confidence" => confidence,
            }))?;
        }
        Ok(out)
    }

    // Returns: The one sentence a position's reason says: for the primary and Backup 1 the model's evidence for the seat;
    //   for a later one why it adds resilience (another account, or the same account as an earlier position, which covers
    //   a model failure only); for a paid API the last-resort rule.
    fn position(&self, i: usize, o: &Offer, shared: Option<usize>) -> Text {
        if !o.planned() {
            return "Paid API, a last resort: used only if it is turned on in Model providers and the run's API spending is \
                    approved."
                .into();
        }
        if i < 2 {
            let line = o.evidence(&self.tiers).0;
            return when(!line.is_empty(), &[&line.first_letter(true), &"."]);
        }
        match shared {
            Some(at) => joined(&[
                &"Same ",
                o.place(),
                &" account as ",
                &spot(at),
                &": it covers a model failure, not a used-up plan.",
            ]),
            None => joined(&[
                &"Another account (",
                o.place(),
                &"): it still works when the accounts before it are at their usage limits.",
            ]),
        }
    }

    // Returns: (why the seat's primary and Backup 1 are what they are, the evidence of both). The text names both with
    //   their sentences, says when Backup 1 shares the primary's subscription, names the reviewers' families (``r``) for a
    //   writer or the writers' (``w``) for a reviewer, and says that an image role's connections send images. The reason is
    //   plain words; the figures each line is cited from, and whether it is provisional, go with its sources (the preview's
    //   Sources).
    fn reason(
        &self,
        chain: &Choices<'py>,
        w: &Families,
        r: &Families,
    ) -> PyResult<(Text, Dict<'py>)> {
        let py = self.class.py();
        let p = &chain[0].offer;
        let work = word(&WORK, &self.seat.profile).unwrap_or_else(|| "this role".into());
        let (line, cited, sources, provisional) = p.evidence(&self.tiers);
        let mut said = joined(&[
            &"For ",
            &work,
            &": ",
            &p.short(),
            &" on ",
            p.place(),
            &when(!line.is_empty(), &[&", ", &line]),
            &".",
        ]);
        let ev = dict!(py, {
            "primary" => line,
            "backup1" => "",
            "primary_model" => p.short(),
            "primary_cited" => cited,
            "backup1_model" => "",
            "backup1_cited" => "",
            "provisional" => provisional,
            "primary_provisional" => provisional,
            "backup1_provisional" => false,
            "sources" => sources.to_vec(),
        });
        if let Some(b) = chain.get(1).map(|c| &c.offer) {
            let (line, cited, more, unsure) = b.evidence(&self.tiers);
            let end = if b.route == p.route && b.planned() {
                "; the same subscription, so it covers a model failure, not a used-up plan."
            } else {
                "."
            };
            let line_said = when(!line.is_empty(), &[&": ", &line]);
            said = joined(&[&said, &" Backup 1 ", &b.short(), &line_said, &end]);
            ev.set_item("backup1", line)?;
            ev.set_item("backup1_model", b.short())?;
            ev.set_item("backup1_cited", cited)?;
            ev.set_item("provisional", provisional || unsure)?;
            ev.set_item("backup1_provisional", unsure)?;
            ev.set_item("sources", each_once(&[sources, more]))?;
        }
        if self.writer && !r.is_empty() {
            said = joined(&[&said, &" Reviewers begin on ", &family_models(r), &"."]);
        } else if self.reviewer && !w.is_empty() {
            let theirs = " Begins outside every builder's and helper's family (";
            said = joined(&[&said, &theirs, &family_models(w), &")."]);
        }
        if self.seat.looks() {
            said.push(" Its connections send images.");
        }
        Ok((said, ev))
    }
}

// Returns: The words of ``lists`` in their order, each once.
fn each_once<'a>(lists: &[&[&'a str]]) -> Vec<&'a str> {
    let mut out = Vec::new();
    for word in lists.iter().copied().flatten() {
        if !out.contains(word) {
            out.push(*word);
        }
    }
    out
}

// ---------------------------------------------------------------- the setup

// What was chosen: each seat's primary, and what the families of both sides came to.
struct Primaries<'py> {
    chosen: Vec<Option<Rc<Choice<'py>>>>,
    // The families the Evaluator left a judged seat out of.
    left_out: Vec<Option<Families>>,
    core: Families,
    writers: Families,
    reviewers: Families,
    evaluator: Families,
}

// Returns: The model families of the first entry of a saved chain; "" for a model whose adapter declares none.
fn saved_family(seat: &Seat<'_>) -> PyResult<Option<Text>> {
    let Some(entry) = seat.current.first().and_then(as_dict) else {
        return Ok(None);
    };
    let Some(model) = some(&entry, "model")? else {
        return Ok(None);
    };
    let family = call(
        entry.py(),
        "harness.providers",
        "family_of",
        (string(&model)?,),
    )?;
    text(&family).map(Some)
}

// Chooses every primary. Order of choice: the writers' (builder, Documentation, then the other writers), each in a family the
// writers already use or one that still leaves every unkept reviewer a model outside them; then reviewers and the Evaluator
// outside every writer's primary family (none, and a gap, when impossible); then the rest, Research outside the Evaluator's
// family when it can.
fn primaries<'py>(roles: &[Role<'py>], long: bool) -> PyResult<Primaries<'py>> {
    let mut held: Vec<Option<Text>> = Vec::new();
    for role in roles {
        held.push(if role.fixed {
            saved_family(&role.seat)?
        } else {
            None
        });
    }
    let mut chosen: Vec<Option<Rc<Choice<'py>>>> = vec![None; roles.len()];
    // Returns: The families the seats ``of`` begin on: a kept seat's saved primary's, else the one's chosen for it so far.
    let families = |chosen: &[Option<Rc<Choice<'py>>>], of: &dyn Fn(&Role<'py>) -> bool| {
        let mut out = Families::new();
        for (i, role) in roles.iter().enumerate().filter(|(_, r)| of(r)) {
            let family = match role.fixed {
                true => held[i].as_ref(),
                false => chosen[i].as_ref().map(|c| &c.offer.family),
            };
            out.extend(family.cloned());
        }
        out
    };
    let core = |r: &Role<'py>| CORE_WRITERS.iter().position(|c| r.seat.profile.is(c));
    let main = |r: &Role<'py>| MAIN_REVIEWERS.iter().any(|m| r.seat.profile.is(m));
    let evaluates = |r: &Role<'py>| r.reviewer && r.seat.profile.is(EVALUATOR);

    // 1. The writers' primaries: the builders and Documentation first (outside a kept reviewer's family when they can be);
    // then the families the reviewers would begin on outside theirs are held for review, and the helpers and readers begin
    // outside those when they can, so a helper's light model never takes the reviewers' only family.
    // Returns: Whether every unkept reviewer with choices still has one outside ``taken``, counting only its subscriptions when
    //   it has any (a paid API is no review capacity to plan on).
    let leaves_review = |taken: &Families| {
        let mut unkept = roles
            .iter()
            .filter(|r| r.reviewer && !r.fixed && !r.open.is_empty());
        unkept.all(|r| {
            let plans = r.open.iter().any(|c| c.offer.planned());
            let mut pool = r.open.iter().filter(|c| !plans || c.offer.planned());
            pool.any(|c| !taken.contains(&c.offer.family))
        })
    };
    // Returns: A writer's primary: from its choices in a family the writers already begin on, or in a new one that still leaves
    //   review possible, outside ``avoid`` when it can; else the best of that pool; else the best of all its choices.
    let first = |role: &Role<'py>, now: Families, avoid: &Families| {
        let fits = |c: &&Rc<Choice<'py>>| {
            let family = &c.offer.family;
            now.contains(family) || {
                let mut more = now.clone();
                more.insert(family.clone());
                leaves_review(&more)
            }
        };
        let pool: Choices<'py> = role.open.iter().filter(fits).cloned().collect();
        let none = Families::new();
        let best = pick(&pool, &role.tiers, avoid, long);
        let best = best.or_else(|| pick(&pool, &role.tiers, &none, long));
        best.or_else(|| pick(&role.open, &role.tiers, &none, long))
            .cloned()
    };
    let mut held_for_review = families(&chosen, &|r| r.reviewer && r.fixed);
    let mut by_core: Vec<usize> = (0..roles.len()).filter(|i| roles[*i].writer).collect();
    by_core.sort_by_key(|i| core(&roles[*i]).unwrap_or(CORE_WRITERS.len()));
    let (cores, helpers): (Vec<usize>, Vec<usize>) = by_core
        .into_iter()
        .partition(|i| core(&roles[*i]).is_some());
    for i in cores {
        let now = families(&chosen, &|r| r.writer);
        chosen[i] = first(&roles[i], now, &held_for_review);
    }
    let cores = families(&chosen, &|r| r.writer && core(r).is_some());
    for role in roles.iter().filter(|r| r.reviewer && !r.fixed && main(r)) {
        let begins = pick(&role.open, &role.tiers, &cores, long);
        held_for_review.extend(begins.map(|c| c.offer.family.clone()));
    }
    for i in helpers {
        let now = families(&chosen, &|r| r.writer);
        chosen[i] = first(&roles[i], now, &held_for_review);
    }
    let writers = families(&chosen, &|r| r.writer);

    // 2. Reviewers and the Evaluator: outside every writer's primary family (the Evaluator also outside a kept Research's), or
    // none (a gap).
    let kept_judged = families(&chosen, &|r| r.judged && r.fixed);
    for (i, role) in roles.iter().enumerate().filter(|(_, r)| r.reviewer) {
        let mut avoid = writers.clone();
        if role.seat.profile.is(EVALUATOR) {
            avoid.extend(kept_judged.iter().cloned());
        }
        chosen[i] = pick(&role.open, &role.tiers, &avoid, long).cloned();
    }
    let reviewers = families(&chosen, &|r| r.reviewer);
    let evaluator = families(&chosen, &evaluates);

    // 3. The rest; Research (judged by the Evaluator) outside its family.
    let mut left_out = vec![None; roles.len()];
    for (i, role) in roles
        .iter()
        .enumerate()
        .filter(|(_, r)| !r.writer && !r.reviewer)
    {
        let mut got = pick(&role.open, &role.tiers, &Families::new(), long);
        if role.judged && !evaluator.is_empty() {
            let outside = pick(&role.open, &role.tiers, &evaluator, long);
            if let (Some(outside), Some(best)) = (outside, got)
                && !outside.offer.is(&best.offer)
            {
                left_out[i] = Some(evaluator.clone());
            }
            got = outside.or(got);
        }
        chosen[i] = got.cloned();
    }
    Ok(Primaries {
        chosen,
        left_out,
        core: cores,
        writers,
        reviewers,
        evaluator,
    })
}

// Returns: (what is missing, one line each; why each seat without a proposal keeps its choice).
fn gaps<'py>(
    py: Python<'py>,
    roles: &[Role<'py>],
    chains: &[Choices<'py>],
    ask: &Ask<'py>,
    api_would: &[bool],
) -> PyResult<(Vec<Text>, Vec<&'static str>)> {
    let (api, never) = (ask.allowed.api, &ask.allowed.never);
    let mut out: Vec<Text> = Vec::new();
    let mut why = vec![""; roles.len()];
    let who = |of: &[usize]| listed(of.iter().map(|i| &roles[*i].seat.name), " and ");
    let mut missing: Vec<usize> = (0..roles.len()).filter(|i| chains[*i].is_empty()).collect();
    if !roles.is_empty() && roles.iter().all(|r| r.open.is_empty()) {
        let connection = if api {
            "model connection"
        } else {
            "subscription"
        };
        out.push(
            format!(
                "No {connection} is connected: connect {CONNECT_HINT} in Model providers; every agent keeps its current \
                 choice."
            )
            .into(),
        );
        why.fill(if api {
            "No model connection is connected; its current choice is kept."
        } else {
            "No subscription is connected; its current choice is kept."
        });
        missing.clear();
    }
    let (vision, missing): (Vec<usize>, Vec<usize>) = missing
        .into_iter()
        .partition(|i| roles[*i].seat.looks() && roles[*i].open.is_empty());
    if !vision.is_empty() {
        let without = !api && vision.iter().any(|i| api_would[*i]);
        out.push(joined(&[
            &"No ",
            &(if api { "connection" } else { "subscription" }),
            &" that sends images to a model is connected",
            &(if without {
                " without API connections"
            } else {
                ""
            }),
            &": connect ",
            &IMAGE_HINT,
            &" for ",
            &who(&vision),
            &" (no model that reads images is usable).",
        ]));
        for i in vision {
            why[i] = "No connection that sends images is usable; its current choice is kept.";
        }
    }
    let (review, other): (Vec<usize>, Vec<usize>) = missing
        .into_iter()
        .partition(|i| roles[*i].reviewer && !roles[*i].open.is_empty());
    if !review.is_empty() {
        let open = roles.iter().flat_map(|r| &r.open);
        let families: Families = open.map(|c| c.offer.family.clone()).collect();
        let paid = |c: &Rc<Choice<'py>>| {
            let o = &c.offer;
            !families.contains(&o.family)
                && c.available
                && o.billing.is("api")
                && !never.contains(&o.route)
        };
        let without = !api
            && review.iter().any(|i| api_would[*i])
            && review.iter().any(|i| roles[*i].all.iter().any(paid));
        out.push(joined(&[
            &"No independent reviewer",
            &(if without {
                " without API connections"
            } else {
                ""
            }),
            &": every usable model is one of the builders' ",
            &family_models(&families),
            &". Connect ",
            &others(py, &families, never)?,
            &" for reviews; reviewers keep their current choice.",
        ]));
        for i in review {
            why[i] = "No model outside the builders' family is usable; its current choice is kept.";
        }
    }
    if !other.is_empty() {
        let end = format!(": connect {CONNECT_HINT} in Model providers.");
        out.push(joined(&[
            &"No usable connection can run ",
            &who(&other),
            &end,
        ]));
        for i in other {
            why[i] = "No usable connection can run it; its current choice is kept.";
        }
    }
    if ask.long {
        let small = |i: &usize| chains[*i].first().is_some_and(|c| c.context < LONG_CONTEXT);
        let short: Vec<usize> = (0..roles.len()).filter(small).collect();
        if !short.is_empty() {
            let line = "No model with a long context window suits ";
            out.push(joined(&[&line, &who(&short), &"."]));
        }
    }
    let all = roles.iter().flat_map(|r| r.all.iter());
    let restricted: BTreeSet<&Text> = all
        .filter(|c| c.kind.is("restricted"))
        .map(|c| c.offer.place())
        .collect();
    for name in restricted {
        let rest = " is used only where its provider's terms allow it, and it is never replaced by the same provider's paid \
                    API.";
        out.push(joined(&[name, &rest]));
    }
    Ok((out, why))
}

// Returns: The paid auxiliary routes as the setup shows them. Adds a gap for one that leaves the setup without.
fn auxiliary<'py>(
    py: Python<'py>,
    aux: &Any<'py>,
    api: bool,
    gaps: &mut Vec<Text>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for x in aux.try_iter()? {
        let x = x?;
        let planned = is(&x.getattr("billing")?, SUBSCRIPTION);
        let searches = is(&x.getattr("kind")?, "web_search");
        let (line, included) = if planned {
            (Text::default(), true)
        } else if api && searches {
            // (Paid web search with API routes allowed: the line says it can be selected for one run; no default setup turns
            // it on.)
            (search_line(&x, false)?.0, true)
        } else {
            let (line, gap) = if searches {
                search_line(&x, true)?
            } else {
                let rest = " is left out: it is a paid API route.";
                (joined(&[&string(&x.getattr("name")?)?, &rest]), true)
            };
            if gap {
                gaps.push(line.clone());
            }
            (line, false)
        };
        out.append(dict!(py, {
            "kind" => x.getattr("kind")?,
            "route" => x.getattr("route")?,
            "name" => x.getattr("name")?,
            "included" => included,
            "line" => line,
        }))?;
    }
    Ok(out)
}

// Returns: The recommended setup (profile_defaults.propose's answer) of ``roles``.
fn propose<'py>(
    world: &World<'py>,
    roles: &[Role<'py>],
    ask: &Ask<'py>,
    aux: &Any<'py>,
    api_would: Option<Dict<'py>>,
) -> PyResult<Dict<'py>> {
    let py = world.py;
    let Primaries {
        chosen,
        left_out,
        core,
        writers,
        reviewers,
        evaluator,
    } = primaries(roles, ask.long)?;
    let mut chains: Vec<Choices<'py>> = Vec::new();
    for (role, primary) in roles.iter().zip(&chosen) {
        let Some(primary) = primary else {
            chains.push(Vec::new());
            continue;
        };
        let mut clear = Clear::default();
        if role.writer {
            // Never the reviewers' family: no writer's fallback can leave a reviewer without an independent model.
            clear.exclude = reviewers.clone();
            clear.exclude.remove(&primary.offer.family);
        } else if role.reviewer {
            (clear.b1, clear.soft) = (core.clone(), writers.clone());
        } else if role.judged {
            (clear.b1, clear.soft) = (evaluator.clone(), evaluator.clone());
        }
        chains.push(chain(
            primary,
            &role.open,
            &role.tiers,
            &clear,
            ask.long,
            ask.backups,
        ));
    }
    let mut would = Vec::new();
    for role in roles {
        would.push(match &api_would {
            Some(told) => some(told, &role.seat.id)?.is_some(),
            None => role.api_would(&ask.allowed.never),
        });
    }
    let (mut missing, why) = gaps(py, roles, &chains, ask, &would)?;
    let aux = auxiliary(py, aux, ask.allowed.api, &mut missing)?;

    // (With no reviewer placed, no family is said to be the writers'.)
    let writers = if reviewers.is_empty() {
        Families::new()
    } else {
        writers
    };
    let agents = PyList::empty(py);
    for (i, role) in roles.iter().enumerate() {
        let told = (&writers, &reviewers, &left_out[i], why[i]);
        agents.append(row(world, role, ask, &chains[i], told)?)?;
    }
    let spread = PyDict::new(py);
    for first in chains.iter().filter_map(|c| c.first()) {
        let route = &first.offer.route;
        let had = spread
            .get_item(route)?
            .map_or(Ok(0), |n| n.extract::<i64>())?;
        spread.set_item(route, had + 1)?;
    }
    // One line per connection placed after the others for a standing usage limit.
    let open = roles.iter().flat_map(|r| &r.open).filter(|c| c.limit);
    let at_limit: BTreeSet<&Text> = open.map(|c| c.offer.place()).collect();
    let rest = " is at its usage limit, so its models are placed after others.";
    let limits: Vec<Text> = at_limit.into_iter().map(|n| joined(&[n, &rest])).collect();
    missing.extend(limits.iter().cloned());
    let sorted = |all: Families| all.into_iter().collect::<Vec<_>>();
    Ok(dict!(py, {
        "agents" => agents,
        "gaps" => missing,
        "limits" => limits,
        "aux" => aux,
        "families" => dict!(py, {"writers" => sorted(writers), "reviewers" => sorted(reviewers)}),
        "spread" => spread,
        "exclude_api" => !ask.allowed.api,
        "allow_api" => ask.allowed.api,
        "subscription_only" => !ask.allowed.api,
    }))
}

// Returns: One agent's row of the setup: its chain now and the proposed one, with their labels, positions, reason, evidence
//   and reasoning settings.
fn row<'py>(
    world: &World<'py>,
    role: &Role<'py>,
    ask: &Ask<'py>,
    chain: &Choices<'py>,
    (writers, reviewers, left_out, why): (&Families, &Families, &Option<Families>, &str),
) -> PyResult<Dict<'py>> {
    let (py, seat) = (world.py, &role.seat);
    let mut now: Vec<(Text, Text)> = Vec::new();
    for entry in seat.current.iter().filter_map(as_dict) {
        if some(&entry, "model")?.is_some() {
            now.push((text_at(&entry, "route")?, text_at(&entry, "model")?));
        }
    }
    let entries = |all: &mut dyn Iterator<Item = (&Text, &Text)>| -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for (route, model) in all {
            out.append(dict!(py, {"route" => route, "model" => model}))?;
        }
        Ok(out)
    };
    let then: Vec<(&Text, &Text)> = chain
        .iter()
        .map(|c| (&c.offer.route, &c.offer.model))
        .collect();
    let same = |i: usize| now.get(i).map(|(r, m)| (r, m)) == then.get(i).copied();
    let changed = !chain.is_empty() && (now.len() != then.len() || !(0..now.len()).all(same));
    let (mut reason, evidence) = if chain.is_empty() {
        (why.into(), PyDict::new(py))
    } else {
        role.reason(chain, writers, reviewers)?
    };
    if !chain.is_empty()
        && let Some(left) = left_out
    {
        let rest = ", so the Evaluator, which judges its work, begins on another family.";
        reason = joined(&[&reason, &" Not on ", &family_models(left), &rest]);
    }
    if changed && !now.is_empty() && same(0) {
        reason = joined(&[&"Keeps its model; its backups change. ", &reason]);
    }
    let known: HashMap<(&Text, &Text), &Rc<Choice<'py>>> = role
        .all
        .iter()
        .map(|c| ((&c.offer.route, &c.offer.model), c))
        .collect();
    let (mut labels, mut billing) = (Vec::new(), Vec::new());
    let unavailable = PyList::empty(py);
    for (route, model) in &now {
        let Some(choice) = known.get(&(route, model)) else {
            labels.push(model.clone());
            billing.push(Text::default());
            unavailable.append("")?;
            continue;
        };
        labels.push(choice.offer.label());
        billing.push(choice.offer.billing.clone());
        if choice.available {
            unavailable.append("")?;
            continue;
        }
        let why = world.worded(&choice.why)?;
        unavailable.append(if why.is_truthy()? {
            why
        } else {
            "Unavailable".into_bound_py_any(py)?
        })?;
    }
    // The role's reasoning setting as each proposed entry would be sent it (role_setup.effort_for: None where the route takes
    // none), and why the role has this demand, with its sources.
    let reasoning = PyList::empty(py);
    for c in chain {
        let given = (&role.tiered, &c.offer.route, &c.offer.model);
        reasoning.append(call(py, ROLES, "effort_for", given)?)?;
    }
    let words = match chain.first() {
        Some(p) => {
            let given = (&role.tiered, &p.offer.route, &p.offer.model);
            call(py, ROLES, "effort_words", given)?
        }
        None => "".into_bound_py_any(py)?,
    };
    let tier = call(py, ROLES, "tier", (&role.tiered,))?;
    let mut sources = texts(&tier.getattr("sources")?)?;
    sources.extend(["claude-effort-api", "chatgpt-selection"].map(Text::from));
    let mut cited: Vec<Text> = Vec::new();
    for source in sources {
        if !cited.contains(&source) {
            cited.push(source);
        }
    }
    Ok(dict!(py, {
        "id" => &seat.id,
        "profile" => &seat.profile,
        "name" => &seat.name,
        "parent" => &seat.parent,
        "current" => entries(&mut now.iter().map(|(r, m)| (r, m)))?,
        "proposed" => if chain.is_empty() {
            None
        } else {
            Some(entries(&mut then.iter().copied())?)
        },
        "demand" => &role.demand,
        "kind" => &seat.kind,
        "proposed_labels" => chain.iter().map(|c| c.offer.label()).collect::<Vec<_>>(),
        "billing" => chain.iter().map(|c| &c.offer.billing).collect::<Vec<_>>(),
        "positions" => role.positions(ask, chain)?,
        "evidence" => evidence,
        "current_labels" => labels,
        "current_billing" => billing,
        "current_unavailable" => unavailable,
        "changed" => changed,
        "reason" => reason,
        "reasoning" => reasoning,
        "reasoning_words" => words,
        "rationale" => tier.getattr("why")?,
        "sources" => cited,
    }))
}

// ---------------------------------------------------------------- what Python calls

type Extra<'py> = (Tiers, Any<'py>, Any<'py>, Text);

// Computes the recommended setup for a set of seats (profile_defaults.propose).
// Inputs: ``seats``: (recommend.Seat, (its tiers, its task class, its demand, the profile role_setup's tables are read for))
//   each; ``options``: {profile: its recommend.Options}, or None to work them out from the connections ``rts``; ``ask``: "aux",
//   "long_context", "allow_api", "api_would", "kept" (profiles whose saved chain stays), "evidence", "images" (the connections
//   that send images), "backups" (the most of a chain), "research" (the research profiles).
#[pyfunction(name = "propose")]
#[pyo3(signature = (seats, options, rts, ask))]
fn proposed<'py>(
    py: Python<'py>,
    seats: Vec<(Any<'py>, Extra<'py>)>,
    options: Option<Dict<'py>>,
    rts: Option<Any<'py>>,
    ask: &Bound<'py, PyDict>,
) -> PyResult<Dict<'py>> {
    let given = |key: &str| ask.as_any().get_item(key);
    let world = World::new(py, rts.clone())?;
    let market = Market::new(&world, rts);
    let api = given("allow_api")?.is_truthy()?;
    let allowed = Allowed::new(py, &given("images")?, api)?;
    let kept = given("kept")?;
    let mut listed: HashMap<Text, Rc<Choices<'py>>> = HashMap::new();
    let (mut all_seats, mut extras) = (Vec::new(), Vec::new());
    for (seat, extra) in seats {
        all_seats.push(Seat::of(&seat)?);
        extras.push(extra);
    }
    let side = |s: &Seat<'py>, side: &str| s.side.is(side);
    let writes: Vec<bool> = all_seats.iter().map(|s| side(s, "writer")).collect();
    let judged = judged(&all_seats, &writes, &texts(&given("research")?)?)?;
    let mut roles = Vec::new();
    for ((seat, extra), judged) in all_seats.into_iter().zip(extras).zip(judged) {
        if !listed.contains_key(&seat.profile) {
            let choices = match &options {
                None => market.choices(&seat.profile)?,
                Some(options) => {
                    let mut out = Vec::new();
                    if let Some(had) = options.get_item(&seat.profile)? {
                        for option in had.try_iter()? {
                            out.push(Rc::new(choice_of(&world, &option?)?));
                        }
                    }
                    out
                }
            };
            listed.insert(seat.profile.clone(), Rc::new(choices));
        }
        let all = listed[&seat.profile].clone();
        let open = |c: &&Rc<Choice<'py>>| !c.offer.retiring && allowed.ok(c, &seat.needs);
        let (tiers, class, demand, tiered) = extra;
        roles.push(Role {
            tiers,
            class,
            demand,
            tiered,
            writer: side(&seat, "writer"),
            reviewer: side(&seat, "reviewer"),
            judged,
            fixed: !seat.current.is_empty() && kept.contains(&seat.profile)?,
            open: all.iter().filter(open).cloned().collect(),
            all,
            seat,
        });
    }
    let evidence = given("evidence")?;
    let ask_for = Ask {
        long: given("long_context")?.is_truthy()?,
        allowed,
        backups: given("backups")?.extract()?,
        evidence: Some(evidence).filter(|e| !e.is_none()),
    };
    let api_would = as_dict(&given("api_would")?);
    propose(&world, &roles, &ask_for, &given("aux")?, api_would)
}

// Returns: Which of ``options`` (recommend.Options) a seat that ``needs`` these may be proposed (profile_defaults.eligible).
#[pyfunction]
fn eligible<'py>(
    py: Python<'py>,
    options: Vec<Any<'py>>,
    needs: &Any<'py>,
    images: &Any<'py>,
    allow_api: bool,
) -> PyResult<Vec<Any<'py>>> {
    let world = World::new(py, None)?;
    let (allowed, needs) = (Allowed::new(py, images, allow_api)?, texts(needs)?);
    let mut out = Vec::new();
    for option in options {
        let choice = choice_of(&world, &option)?;
        if !choice.offer.retiring && allowed.ok(&choice, &needs) {
            out.push(option);
        }
    }
    Ok(out)
}

// Returns: Whether option ``o``'s model is in the first of ``tiers``.
#[pyfunction(name = "suited")]
fn suits_first<'py>(py: Python<'py>, o: Any<'py>, tiers: Tiers) -> PyResult<bool> {
    Ok(suited(
        &choice_of(&World::new(py, None)?, &o)?.offer,
        &tiers,
    ))
}

// Returns: The chain of a seat with these ``tiers`` that begins on ``primary``, from ``pool`` (recommend.Options), with
//   nothing to keep clear of.
#[pyfunction(name = "chain")]
fn chain_of<'py>(
    py: Python<'py>,
    primary: Any<'py>,
    pool: Vec<Any<'py>>,
    tiers: Tiers,
    backups: usize,
) -> PyResult<Vec<Any<'py>>> {
    let world = World::new(py, None)?;
    let first = Rc::new(choice_of(&world, &primary)?);
    let mut all = Vec::new();
    for option in &pool {
        all.push(Rc::new(choice_of(&world, option)?));
    }
    let mut out = vec![primary];
    for choice in &chain(&first, &all, &tiers, &Clear::default(), false, backups)[1..] {
        if let Some(at) = all.iter().position(|c| Rc::ptr_eq(c, choice)) {
            out.push(pool[at].clone());
        }
    }
    Ok(out)
}

// What harness/runtime/profile_defaults.py calls.
#[pymodule(name = "profile_defaults")]
pub mod part {
    #[pymodule_export]
    use super::{chain_of, eligible, proposed, suits_first};
    #[pymodule_export]
    const PAID_NOTE: &str = super::PAID_NOTE;
}
