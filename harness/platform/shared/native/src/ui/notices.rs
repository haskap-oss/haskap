// harness/platform/shared/native/src/ui/notices.rs
// Purpose: What the notifications say: of each source read now and what was last seen of it, the changes a person wants
//   to know, each said once. An answer or a question of Haskap's, a run's decision, limit and end, its pull request,
//   the services' own notices, a crew's invite, and the workflows that run at set times or before a merge.
// Used by: lib.rs (harness/ui/notifications_routes.py, which reads the sources; its NOTICE_WORDS are the sentences).

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList, PySet};

use super::data::{Any, Dict, at, dict, is, is_text, items, raw, some, string, text};
use super::words::{Sentences, say};
use crate::data::{as_dict, call, dict_at};
use crate::py::{Text, joined};

// The states of a run that is not at its end.
const LIVE: [&str; 4] = ["running", "starting", "waiting", "paused"];
// What event each phase of a pull request is.
const PHASES: [(&str, &str); 6] = [
    ("ready", "done"),
    ("merged", "done"),
    ("failed", "failed"),
    ("changes", "failed"),
    ("conflict", "failed"),
    ("blocked", "failed"),
];
// What event each kind of a service's notice is (harness.entries.services NOTIFY), and its title.
const SERVICES: [(&str, &str, &str); 7] = [
    ("answering", "done", "service_answering"),
    ("off", "done", "service_off"),
    ("stopped", "failed", "service_stopped"),
    ("failing", "failed", "service_failing"),
    ("limit", "failed", "service_limit"),
    ("skipped", "failed", "service_skipped"),
    ("asking", "question", "question"),
];

// Returns: The text of ``parts``, one after the other.
macro_rules! key {
    ($($part:expr),+) => { joined(&[$(&$part),+]) };
}

// Returns: Whether ``d`` has a value under ``key`` that Python takes for true.
fn has(d: &Dict<'_>, key: &str) -> PyResult<bool> {
    Ok(some(d, key)?.is_some())
}

// Returns: Whether ``a.get(key)`` and ``b.get(key)`` are equal.
fn same(a: &Dict<'_>, b: &Dict<'_>, key: &str) -> PyResult<bool> {
    raw(a, key)?.eq(raw(b, key)?)
}

// Returns: The dict ``all.get(key)``, None where there is none or an empty one.
fn held<'py>(all: &Dict<'py>, key: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    Ok(match all.get_item(key)? {
        Some(d) if d.is_truthy()? => Some(d.cast_into()?),
        _ => None,
    })
}

// Returns: ``d`` with the keys ``keys`` alone.
fn only<'py>(d: &Dict<'py>, keys: &[&str]) -> PyResult<Dict<'py>> {
    let out = PyDict::new(d.py());
    for key in keys {
        out.set_item(key, raw(d, key)?)?;
    }
    Ok(out)
}

// Returns: The pairs of ``d``, each value a dict.
fn pairs<'py>(d: &Dict<'py>) -> PyResult<Vec<(Any<'py>, Dict<'py>)>> {
    d.iter().map(|(k, v)| Ok((k, v.cast_into()?))).collect()
}

// What is to be said, and the keys of what needs no one any more.
struct Out<'py> {
    adds: Bound<'py, PyList>,
    resolves: Bound<'py, PySet>,
}

impl<'py> Out<'py> {
    fn add(&self, item: Dict<'py>, common: Option<&Dict<'py>>) -> PyResult<()> {
        if let Some(common) = common {
            item.update(common.as_mapping())?;
        }
        self.adds.append(item)
    }

    fn resolve(&self, key: Text) -> PyResult<()> {
        self.resolves.add(key)
    }
}

// What is open where a run is spoken of.
struct Spoken<'py> {
    place: Any<'py>,
    goal: Any<'py>,
    title: Any<'py>,
    part: &'static str,
    common: Dict<'py>,
}

#[pyclass(frozen)]
struct Notices {
    words: Py<Sentences>,
}

impl Notices {
    // Says the changes of the conversations with Haskap: an answer, a stop, a question.
    fn planner<'py>(
        &self,
        out: &Out<'py>,
        was: Option<Dict<'py>>,
        now: &Dict<'py>,
    ) -> PyResult<()> {
        let (py, all) = (now.py(), self.words.get());
        let is_first = was.is_none();
        let was = was.unwrap_or_else(|| PyDict::new(py));
        for (cid, c) in pairs(now)? {
            let before = was.get_item(&cid)?.filter(|b| !b.is_none());
            let before = before.map(|b| b.cast_into::<PyDict>()).transpose()?;
            let title = raw(&c, "title")?;
            let common = dict!(py, {
                "open" => dict!(py, {"kind" => "planner", "id" => &cid}),
                "conversation" => &cid,
                "part" => "turn-toast",
                "name" => &title,
            });
            let key = key!("planner:", string(&cid)?, ":ask");
            let asked = before.as_ref().map_or(Ok(false), |b| has(b, "asking"))?;
            let asks = has(&c, "asking")?;
            if asks && !asked {
                let item = dict!(py, {
                    "event" => "question",
                    "title" => say!(all, py, "question")?,
                    "words" => say!(all, py, "haskap_waits")?,
                    "where" => say!(all, py, "conversation_of", title = &title)?,
                    "key" => key,
                    "action" => say!(all, py, "answer")?,
                });
                out.add(item, Some(&common))?;
            } else if !asks && asked {
                out.resolve(key)?;
            }
            let spoke = before.as_ref().map_or(Ok(false), |b| has(b, "speaking"))?;
            if is_first || !spoke || has(&c, "speaking")? || asks {
                continue;
            }
            let is_stopped = has(&c, "stop")?;
            let said = if is_stopped {
                "turn_stopped"
            } else {
                "answered"
            };
            let item = dict!(py, {
                "event" => "done",
                "title" => say!(all, py, said)?,
                "words" => &title,
                "where" => say!(all, py, "conversation")?,
            });
            if is_stopped {
                item.set_item("bad", true)?;
            }
            out.add(item, Some(&common))?;
        }
        Ok(())
    }

    // Says the changes of host runs: a decision, a question, a browser's approval, a spending limit, the end, and its
    //   pull request.
    fn runs<'py>(
        &self,
        out: &Out<'py>,
        was: &Dict<'py>,
        now: &Dict<'py>,
        planner: &Dict<'py>,
    ) -> PyResult<()> {
        let py = now.py();
        let conversations = pairs(planner)?;
        for (rid, r) in pairs(now)? {
            let before = was.get_item(&rid)?.filter(|b| !b.is_none());
            let is_known = before.is_some();
            let before = match before {
                Some(b) if b.is_truthy()? => b.cast_into()?,
                _ => PyDict::new(py),
            };
            let spoken = self.spoken(&rid, &r, &conversations)?;
            self.needs(out, &rid, &r, &before, &spoken)?;
            self.ended(out, &rid, &r, &before, &spoken)?;
            self.pull(out, &rid, &r, &before, &spoken, is_known)?;
        }
        Ok(())
    }

    // Returns: What the entry run ``r`` was started for is called.
    fn name<'py>(&self, r: &Dict<'py>) -> PyResult<Any<'py>> {
        for key in ["entry_name", "entry"] {
            if let Some(name) = some(r, key)? {
                return Ok(name);
            }
        }
        say!(self.words.get(), r.py(), "an_extra")
    }

    // Returns: How run ``rid`` is spoken of: where it is, what it does, and the conversation it is part of.
    fn spoken<'py>(
        &self,
        rid: &Any<'py>,
        r: &Dict<'py>,
        conversations: &[(Any<'py>, Dict<'py>)],
    ) -> PyResult<Spoken<'py>> {
        let (py, all) = (r.py(), self.words.get());
        let none = || Ok::<_, PyErr>("".into_pyobject(py)?.into_any());
        let (mut cid, mut title) = (none()?, none()?);
        for (id, c) in conversations {
            if at(c, "runs")?.is_some_and(|l| l.contains(rid).unwrap_or(false)) {
                (cid, title) = (id.clone(), some(c, "title")?.map_or_else(none, Ok)?);
                break;
            }
        }
        let name = self.name(r)?;
        let purpose = text(r, "purpose")?;
        let place = if cid.is_truthy()? {
            say!(all, py, "conversation_of", title = &title)?
        } else if purpose.is("scheduled") {
            say!(all, py, "catalog_job", name = &name)?
        } else if !purpose.is_empty() {
            say!(all, py, "catalog", name = &name)?
        } else {
            say!(all, py, "run")?
        };
        let goal = match some(r, "goal")? {
            Some(goal) => goal,
            None if !purpose.is_empty() => name,
            None => say!(all, py, "the_run")?,
        };
        Ok(Spoken {
            place,
            goal,
            title,
            part: if purpose.is("service") {
                "service-toast"
            } else {
                "run-toast"
            },
            common: dict!(py, {
                "open" => dict!(py, {"kind" => "entryrun", "id" => rid}),
                "conversation" => cid,
                "run" => rid,
            }),
        })
    }

    // Says what run ``rid`` waits for the person with, each once, and what it waits for no more.
    fn needs<'py>(
        &self,
        out: &Out<'py>,
        rid: &Any<'py>,
        r: &Dict<'py>,
        b: &Dict<'py>,
        spoken: &Spoken<'py>,
    ) -> PyResult<()> {
        let (py, all) = (r.py(), self.words.get());
        let id = string(rid)?;
        let need =
            |flag: bool, was: bool, kind: &str, say: &dyn Fn() -> PyResult<[Any<'py>; 3]>| {
                let key = key!("run:", id, ":", kind);
                if flag && !was {
                    let [title, words, action] = say()?;
                    let event = if kind == "ask" {
                        "question"
                    } else {
                        "approval"
                    };
                    let item = dict!(py, {
                        "event" => event,
                        "title" => title,
                        "words" => words,
                        "where" => &spoken.place,
                        "key" => key,
                        "action" => action,
                        "part" => spoken.part,
                    });
                    out.add(item, Some(&spoken.common))?;
                } else if !flag && was {
                    out.resolve(key)?;
                }
                PyResult::Ok(())
            };
        let approval =
            |words: Any<'py>| Ok([say!(all, py, "approval")?, words, say!(all, py, "review")?]);
        // (A round before a merge that Haskap is ending asks for nothing any more.)
        let waits =
            |r: &Dict<'py>| Ok::<_, PyErr>(is(r, "state", "waiting")? && !has(r, "outdated")?);
        need(waits(r)?, waits(b)?, "decide", &|| {
            approval(say!(all, py, "run_decision", goal = &spoken.goal)?)
        })?;
        // (A service's spending limit is said by the service's own notice.)
        let limit = |r: &Dict<'py>| {
            let at_limit = is(r, "state", "paused")? && is(r, "reason", "budget")?;
            Ok::<_, PyErr>(at_limit && !has(r, "outdated")?)
        };
        let is_limit = limit(r)? && !is(r, "purpose", "service")?;
        need(is_limit, limit(b)?, "budget", &|| {
            approval(say!(all, py, "run_limit", goal = &spoken.goal)?)
        })?;
        need(has(r, "question")?, has(b, "question")?, "ask", &|| {
            let question = raw(r, "question")?;
            let words = match has(r, "purpose")? {
                true => say!(all, py, "asks", name = self.name(r)?, question = question)?,
                false => question,
            };
            Ok([say!(all, py, "question")?, words, say!(all, py, "answer")?])
        })?;
        need(has(r, "browser")?, has(b, "browser")?, "browser", &|| {
            approval(raw(r, "browser")?)
        })
    }

    // Says the end of run ``rid``, once, when it was live at the last look. (A service's or a setup step's end is said by
    //   the service's own notices or its page, an agent's own run's by the agent in the chat; a round before a merge that
    //   Haskap ended, its pull request having moved on, did not fail.)
    fn ended<'py>(
        &self,
        out: &Out<'py>,
        rid: &Any<'py>,
        r: &Dict<'py>,
        b: &Dict<'py>,
        spoken: &Spoken<'py>,
    ) -> PyResult<()> {
        let (py, all) = (r.py(), self.words.get());
        let (state, purpose) = (text(r, "state")?, text(r, "purpose")?);
        let live = |s: &Any<'py>| LIVE.iter().any(|l| is_text(s, l));
        if !at(b, "state")?.is_some_and(|s| live(&s))
            || live(&raw(r, "state")?)
            || ["service", "setup", "agent"].iter().any(|p| purpose.is(p))
            || has(r, "outdated")?
        {
            return Ok(());
        }
        let is_job = purpose.is("scheduled");
        let failed = |title: &str, words: Any<'py>| {
            let item = dict!(py, {
                "event" => "failed",
                "title" => say!(all, py, title)?,
                "words" => words,
                "where" => &spoken.place,
                "action" => say!(all, py, "open_run")?,
                "part" => spoken.part,
                "key" => key!("run:", string(rid)?, ":end"),
            });
            out.add(item, Some(&spoken.common))
        };
        if state.is("ended") && is(r, "outcome", "completed")? {
            if !is_job {
                let item = dict!(py, {
                    "event" => "done",
                    "title" => say!(all, py, "run_finished")?,
                    "words" => &spoken.goal,
                    "where" => &spoken.place,
                    "part" => spoken.part,
                });
                out.add(item, Some(&spoken.common))?;
            }
            Ok(())
        } else if has(r, "schedule")? {
            // (Said once while the reason is the same: schedules.)
            Ok(())
        } else if state.is("ended") && !is(r, "outcome", "rejected")? {
            let words = say!(all, py, "not_finished", goal = &spoken.goal)?;
            failed(if is_job { "job_failed" } else { "run_failed" }, words)
        } else if state.is("interrupted") {
            failed(
                if is_job { "job_stopped" } else { "run_stopped" },
                spoken.goal.clone(),
            )
        } else if state.is("not_started") {
            failed(
                if is_job {
                    "job_not_started"
                } else {
                    "run_not_started"
                },
                spoken.goal.clone(),
            )
        } else {
            Ok(())
        }
    }

    // Says the phase the pull request of run ``rid`` came to. On first seeing a run, only what still needs the person.
    fn pull<'py>(
        &self,
        out: &Out<'py>,
        rid: &Any<'py>,
        r: &Dict<'py>,
        b: &Dict<'py>,
        spoken: &Spoken<'py>,
        is_known: bool,
    ) -> PyResult<()> {
        let (py, all) = (r.py(), self.words.get());
        let (pull, was) = (dict_at(r, "pr")?, dict_at(b, "pr")?);
        let Some(phase) = some(&pull, "phase")? else {
            return Ok(());
        };
        if same(&pull, &was, "phase")? {
            return Ok(());
        }
        // Earlier blockers are done with even when the new phase (pending, closed, ...) says nothing.
        let key = |phase: &str| PyResult::Ok(key!("run:", string(rid)?, ":pr:", phase));
        for (previous, kind) in PHASES {
            if kind == "failed" && !is_text(&phase, previous) {
                out.resolve(key(previous)?)?;
            }
        }
        let found = PHASES.iter().find(|(p, _)| is_text(&phase, p));
        let Some((phase, event)) = found.filter(|(_, event)| is_known || *event != "done") else {
            return Ok(());
        };
        let n = raw(&pull, "number")?;
        let title = match *phase {
            "blocked" => {
                let name = text(&pull, "workflow")?;
                say!(all, py, "pull_blocked", n = n, name = name)?
            }
            "ready" => say!(all, py, "pull_ready", n = n)?,
            "merged" => say!(all, py, "pull_merged", n = n)?,
            "failed" => say!(all, py, "pull_failed", n = n)?,
            "changes" => match some(&pull, "who")? {
                Some(who) => say!(all, py, "pull_changes", n = n, who = who)?,
                None => say!(all, py, "pull_changes_of_one", n = n)?,
            },
            _ => say!(all, py, "pull_conflict", n = n)?,
        };
        let check = if *phase == "failed" {
            some(&pull, "check")?
        } else {
            None
        };
        let words = match check {
            Some(check) => check,
            None if spoken.title.is_truthy()? => spoken.title.clone(),
            None => spoken.goal.clone(),
        };
        let item = dict!(py, {
            "event" => event,
            "title" => title,
            "words" => words,
            "where" => &spoken.place,
            "action" => "",
            "part" => "pr-toast",
            "key" => "",
        });
        if *event == "failed" {
            item.set_item("action", say!(all, py, "open_run")?)?;
            item.set_item("key", key(phase)?)?;
        }
        out.add(item, Some(&spoken.common))
    }

    // Says the services' and scheduled jobs' notices.
    fn services<'py>(&self, out: &Out<'py>, notices: &[Dict<'py>]) -> PyResult<()> {
        for n in notices {
            let (py, all) = (n.py(), self.words.get());
            let kind = text(n, "kind")?;
            let Some((_, event, title)) = SERVICES.iter().find(|(k, _, _)| kind.is(k)) else {
                continue;
            };
            let first = |keys: &[&str]| {
                for key in keys {
                    let said = text(n, key)?;
                    if !said.is_empty() {
                        return Ok(said);
                    }
                }
                PyResult::Ok(Text::default())
            };
            let name = first(&["name", "entry_name", "entry"])?;
            let place = first(&["entry_name", "name", "entry"])?;
            let place = match is(n, "point", "cron")? {
                true => say!(all, py, "catalog_jobs", name = place)?,
                false => say!(all, py, "catalog", name = place)?,
            };
            let title = match title.starts_with("service_") && !kind.is("skipped") {
                true => say!(all, py, title, name = name)?,
                false => say!(all, py, title)?,
            };
            let run = text(n, "run")?;
            let asks = kind.is("asking") && !run.is_empty();
            // (A service's words kept with their saying: the list says them in the language in force when it is read.)
            let words = match at(n, "say")?.and_then(|s| as_dict(&s)) {
                Some(said) => call(py, "harness.runtime.language", "kept", (said,))?,
                None => text(n, "words")?.into_pyobject(py)?.into_any(),
            };
            let item = dict!(py, {
                "event" => event,
                "title" => title,
                "words" => words,
                "where" => place,
                "run" => &run,
                "part" => "service-toast",
                "action" => "",
                "key" => "",
            });
            if asks {
                item.set_item("open", dict!(py, {"kind" => "entryrun", "id" => &run}))?;
                item.set_item("action", say!(all, py, "answer")?)?;
                item.set_item("key", key!("run:", run, ":ask"))?;
            } else {
                let open = dict!(py, {"kind" => "catalog", "id" => text(n, "entry")?});
                item.set_item("open", open)?;
                if *event != "done" {
                    item.set_item("action", say!(all, py, "open")?)?;
                }
            }
            out.add(item, None)?;
        }
        Ok(())
    }

    // Says each crew invite that arrived (it needs the person: Join or Decline in Settings, Crews), and resolves the
    //   ones answered.
    fn invites<'py>(&self, out: &Out<'py>, was: &Dict<'py>, now: &Dict<'py>) -> PyResult<()> {
        let (py, all) = (now.py(), self.words.get());
        for (cid, row) in pairs(now)? {
            if was.contains(&cid)? {
                continue;
            }
            let crew = raw(&row, "name")?;
            let words = match some(&row, "host_name")? {
                Some(who) => say!(all, py, "invite_of", who = who, crew = crew)?,
                None => say!(all, py, "invite", crew = crew)?,
            };
            let item = dict!(py, {
                "event" => "question",
                "title" => say!(all, py, "asked_to_join")?,
                "words" => words,
                "where" => say!(all, py, "crews")?,
                "open" => dict!(py, {"kind" => "settings", "id" => "crews"}),
                "key" => key!("crew-invite:", string(&cid)?),
                "action" => say!(all, py, "answer")?,
                "part" => "crew-invite-toast",
            });
            out.add(item, None)?;
        }
        for cid in was.keys() {
            if !now.contains(&cid)? {
                out.resolve(key!("crew-invite:", string(&cid)?))?;
            }
        }
        Ok(())
    }

    // Says each pull request of the person's own that the workflow before a merge could not start on, once, and again
    //   when what it waits for changed; resolves the ones gone.
    fn pushed<'py>(&self, out: &Out<'py>, was: &Dict<'py>, now: &Dict<'py>) -> PyResult<()> {
        let (py, all) = (now.py(), self.words.get());
        for (id, p) in pairs(now)? {
            let confirm = has(&p, "confirm")?;
            let (what, other) = match confirm {
                true => ("confirm", "blocked"),
                false => ("blocked", "confirm"),
            };
            if held(was, &id)?.map_or(Ok(false), |w| is(&w, "what", what))? {
                continue;
            }
            let id = string(&id)?;
            out.resolve(key!("pushed:", id, ":", other))?;
            let (event, title) = match confirm {
                true => ("approval", "pushed_confirm"),
                false => ("failed", "pushed_blocked"),
            };
            let (name, n) = (raw(&p, "name")?, raw(&p, "number")?);
            let raw_id: &[u8] = id.as_ref();
            let repo = raw_id
                .iter()
                .rposition(|b| *b == b'#')
                .unwrap_or(raw_id.len());
            let item = dict!(py, {
                "event" => event,
                "title" => say!(all, py, title, name = name, n = n)?,
                "words" => raw(&p, "why")?,
                "where" => Text::part(&raw_id[..repo]),
                "open" => dict!(py, {"kind" => "profiles", "id" => "workflows"}),
                "key" => key!("pushed:", id, ":", what),
                "action" => say!(all, py, "review")?,
                "part" => "pr-toast",
            });
            out.add(item, None)?;
        }
        for (id, before) in pairs(was)? {
            if !now.contains(&id)? {
                let what = string(&raw(&before, "what")?)?;
                out.resolve(key!("pushed:", string(&id)?, ":", what))?;
            }
        }
        Ok(())
    }

    // Says a scheduled workflow that ran after its time or whose time was skipped, once each, and one that could not
    //   start or did not finish: again only when the reason changes, and done with once a run of it goes well or the
    //   schedule is deleted.
    fn schedules<'py>(&self, out: &Out<'py>, was: &Dict<'py>, now: &Dict<'py>) -> PyResult<()> {
        let (py, all) = (now.py(), self.words.get());
        for (sid, s) in pairs(now)? {
            let before = held(was, &sid)?.unwrap_or_else(|| PyDict::new(py));
            let name = raw(&s, "name")?;
            let when = || call(py, "harness.ui.clock", "text", (raw(&s, "due")?,));
            let of_run = |id: Any<'py>| {
                PyResult::Ok(dict!(py, {
                    "open" => dict!(py, {"kind" => "entryrun", "id" => &id}),
                    "run" => &id,
                    "part" => "run-toast",
                    "where" => say!(all, py, "schedule")?,
                }))
            };
            if has(&s, "late")? && !same(&s, &before, "late")? {
                let times = raw(&s, "times")?;
                let words = match times.gt(1)? {
                    true => say!(all, py, "late_times", when = when()?, n = times)?,
                    false => say!(all, py, "late_once", when = when()?)?,
                };
                let title = say!(all, py, "runs_late", name = &name)?;
                let item = dict!(py, {"event" => "done", "title" => title, "words" => words});
                out.add(item, Some(&of_run(raw(&s, "run_id")?)?))?;
            }
            if has(&s, "skipped")? && !same(&s, &before, "skipped")? {
                let title = say!(all, py, "was_skipped", name = &name)?;
                let words = say!(all, py, "still_going", when = when()?)?;
                let item = dict!(py, {"event" => "done", "title" => title, "words" => words});
                out.add(item, Some(&of_run(raw(&s, "run_id")?)?))?;
            }
            let id = key!("schedule:", string(&sid)?);
            let Some(trouble) = at(&s, "trouble")? else {
                if has(&before, "what")? {
                    out.resolve(id)?;
                }
                continue;
            };
            if same(&s, &before, "what")? {
                continue;
            }
            // (What was said of it before, for another reason.)
            out.resolve(id.clone())?;
            let trouble: Dict<'py> = trouble.cast_into()?;
            let common = dict!(py, {
                "open" => dict!(py, {"kind" => "profiles", "id" => "workflows", "schedule" => &sid}),
                "part" => "run-toast",
                "where" => say!(all, py, "schedule")?,
                "key" => id,
            });
            let (event, title, words, action, with) = if is(&trouble, "kind", "confirm")? {
                let mut words = Text::default();
                for (i, one) in items(&trouble, "confirm")?.iter().enumerate() {
                    if i > 0 {
                        words.push(" ");
                    }
                    words.push(string(&one.get_item("text")?)?);
                }
                let words = words.into_pyobject(py)?.into_any();
                ("approval", "schedule_confirm", words, "review", None)
            } else if is(&trouble, "kind", "blocked")? {
                (
                    "failed",
                    "schedule_blocked",
                    raw(&trouble, "why")?,
                    "review",
                    None,
                )
            } else {
                let run = of_run(raw(&trouble, "run_id")?)?;
                (
                    "failed",
                    "schedule_failed",
                    raw(&trouble, "why")?,
                    "open_run",
                    Some(run),
                )
            };
            let item = dict!(py, {
                "event" => event,
                "title" => say!(all, py, title, name = &name)?,
                "words" => words,
                "action" => say!(all, py, action)?,
            });
            item.update(common.as_mapping())?;
            out.add(item, with.as_ref())?;
        }
        for (sid, before) in pairs(was)? {
            if !now.contains(&sid)? && has(&before, "what")? {
                out.resolve(key!("schedule:", string(&sid)?))?;
            }
        }
        Ok(())
    }
}

#[pymethods]
impl Notices {
    #[new]
    fn new(words: Py<Sentences>) -> Self {
        Notices { words }
    }

    // Returns: (what is seen now, [the notices to add], {the keys done with}), of what was ``seen`` at the last look and
    //   the sources as read now, each None where it could not be: what was seen of it then stays. The first look at a
    //   source says what needs the person now and nothing that already finished. ``services``: (their notices since, when
    //   they were read).
    #[expect(clippy::too_many_arguments, reason = "one for each source")]
    fn decide<'py>(
        &self,
        seen: Dict<'py>,
        services: Option<(Vec<Dict<'py>>, f64)>,
        planner: Option<Dict<'py>>,
        runs: Option<Dict<'py>>,
        invites: Option<Dict<'py>>,
        pushed: Option<Dict<'py>>,
        timed: Option<Dict<'py>>,
    ) -> PyResult<(Dict<'py>, Bound<'py, PyList>, Bound<'py, PySet>)> {
        let py = seen.py();
        let out = Out {
            adds: PyList::empty(py),
            resolves: PySet::empty(py)?,
        };
        let new = seen.copy()?;
        // (Without what Python has for false, as ``before or {}``.)
        let was = |key: &str| dict_at(&seen, key);
        if let Some((notices, at_now)) = services {
            if seen.contains("services_after")? {
                self.services(&out, &notices)?;
                let float = py.get_type::<PyFloat>();
                let number = |d: &Dict<'py>, key: &str| -> PyResult<f64> {
                    let held = some(d, key)?;
                    held.map_or(Ok(0.0), |v| float.call1((v,))?.extract())
                };
                let mut last = number(&seen, "services_after")?;
                for n in &notices {
                    last = last.max(number(n, "at")?);
                }
                new.set_item("services_after", last)?;
            } else {
                new.set_item("services_after", at_now)?;
            }
        }
        // Keeps of each of ``all`` what ``of`` says under ``key``.
        let keep = |key: &str, all: &Dict<'py>, of: &dyn Fn(&Dict<'py>) -> PyResult<Dict<'py>>| {
            let kept = PyDict::new(py);
            for (id, one) in pairs(all)? {
                kept.set_item(id, of(&one)?)?;
            }
            new.set_item(key, kept)
        };
        if let Some(now) = &planner {
            let before = at(&seen, "planner")?.map(|b| b.cast_into()).transpose()?;
            self.planner(&out, before, now)?;
            keep("planner", now, &|c| {
                only(c, &["speaking", "asking", "stop"])
            })?;
        }
        if let Some(now) = &runs {
            let none = PyDict::new(py);
            self.runs(&out, &was("runs")?, now, planner.as_ref().unwrap_or(&none))?;
            keep("runs", now, &|r| {
                let pull = some(r, "pr")?.and_then(|p| as_dict(&p));
                let pull = pull.map(|p| only(&p, &["phase"])).transpose()?;
                Ok(dict!(py, {
                    "state" => raw(r, "state")?,
                    "reason" => raw(r, "reason")?,
                    "question" => has(r, "question")?,
                    "browser" => has(r, "browser")?,
                    "pr" => pull,
                }))
            })?;
        }
        if let Some(now) = &invites {
            self.invites(&out, &was("crew_invites")?, now)?;
            keep("crew_invites", now, &|_| Ok(PyDict::new(py)))?;
        }
        if let Some(now) = &pushed {
            self.pushed(&out, &was("pushed")?, now)?;
            keep("pushed", now, &|p| {
                let what = if has(p, "confirm")? {
                    "confirm"
                } else {
                    "blocked"
                };
                Ok(dict!(py, {"what" => what}))
            })?;
        }
        if let Some(now) = &timed {
            self.schedules(&out, &was("schedules")?, now)?;
            keep("schedules", now, &|s| only(s, &["what", "late", "skipped"]))?;
        }
        Ok((new, out.adds, out.resolves))
    }
}

#[pymodule(name = "notices")]
pub mod part {
    #[pymodule_export]
    use super::Notices;
}
