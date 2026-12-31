// harness/platform/shared/native/src/haskap_agents/floor.rs
// Purpose: What the group chat's floor reads in words: whether the person asks everyone, asks for more replies or lets
//   agents go, whether a text is about an agent's area, and what an agent's brief says of the others. English, and
//   each language Haskap's page is translated into.
// Used by: harness/haskap_agents/floor.py, quoted.py; group_round.rs, group_said.rs.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use pyo3::prelude::*;

use super::handles::{all_in, calls, composed};
use super::say::{first, join, say, there, word};
use crate::chars;
use crate::data::{Any, Dict, as_dict, is, items_at, some, string, text, text_at};
use crate::py::Text;
use crate::pyre::{Halves, Lazy, Re};
use crate::runtime::text_words::{self, is_cjk, latin_folded, said};

// "@all": every agent in the chat, asked at once. The word is the same in every language and is no agent's @ name.
const EVERYONE: &str = "all";
// The most agent replies one message of the person's gets, unless they ask for more.
const REPLY_CAP: usize = 2;
// What a quoted run output stands between (harness/ui/page/run_cards.js writes the same two).
const OPEN: &str = "<<<run output";
const CLOSE: &str = "end of run output>>>";

// Words that say nothing about a topic.
const STOP: &str = "\
    a an and any are as at be but by can could do does for from had has have how i if in into is it its \
    just may me might more most my no not of on or our out over so some than that the their them then \
    there these they this those to too up us very was we were what when where which who why will with \
    would you your about also all each every few other such own same only both whether while should \
    shall ok okay please thanks thank";
// The same in the other languages of Haskap's page (accents dropped; Chinese, Japanese and Korean as pairs of
//   characters). None is an English word.
const STOP_OTHER: &str = "\
    der das dem des und oder aber ein eine einen einem einer ist sind von auf aus bei nach unter wie was \
    wer wenn dass nicht auch noch nur sehr kann konnen soll sollte wir ihr sie ich mir mich uns euch \
    bitte danke diese dieser dieses jede jeder alle mehr les une sont avec pour sur dans que qui quoi \
    comment mais pas tres aussi nous vous ils elles leur leurs cette ces ses tous toutes merci peut \
    peuvent doit etre avoir los las una uno unos unas del por como pero mas muy tambien este esta estos \
    estas ese esa estan ser sobre entre todo todos gracias puede pueden umas muito isso isto sao estao \
    obrigado obrigada pode podem nao और है हैं का की के में से को पर यह वह एक भी तो कि क्या कैसे लिए साथ \
    नहीं कृपया 我们 你们 他们 这个 那个 一个 什么 怎么 可以 没有 不是 就是 还是 因为 所以 如果 但是 然后 请帮 帮我 です ます して した これ それ この その くだ ださ \
    さい から まで ので には では のは 그리 리고 하지 지만 합니 니다 있습 습니 해주 주세 세요 입니";
// The person asking for more than REPLY_CAP replies.
const MORE: &str = r"\b(?:every(?:one|body)|all of you|each of you|you all|all (?:the )?agents|every agent|all three|all four|anyone else)\b";
// The same in the other languages of Haskap's page (on text made plain: NFKC).
const MORE_OTHER: &[&str] = &[
    "ihr alle",
    "euch alle",
    "jeder von euch",
    "alle Agenten",
    "alle drei",
    "alle vier",
    "vous tous",
    "vous toutes",
    "chacun de vous",
    "tout le monde",
    "tous les agents",
    "todos ustedes",
    "todos vosotros",
    "cada uno de ustedes",
    "todos los agentes",
    "todo el mundo",
    "todos vocês",
    "cada um de vocês",
    "todos os agentes",
    "todo mundo",
    "皆さん",
    "みなさん",
    "みんな",
    "全員",
    "全てのエージェント",
    "すべてのエージェント",
    "여러분",
    "다들",
    "모두들",
    "모든 에이전트",
    "大家",
    "你们所有人",
    "你们每个人",
    "所有代理",
    "每个人",
    "आप सब",
    "आप सभी",
    "तुम सब",
    "सभी एजेंट",
    "हर कोई",
];
// The person letting agents go: "@critic you can go", "everyone can go" ("you can go ahead" and "you can go on" ask
//   for more, and let no one go).
const NOT_ON: &str = r"(?!\s+(?:ahead|on|over|through|deeper|further)\b)";
// The same in the other languages of Haskap's page: "@critic du kannst gehen", "@critic もう大丈夫です",
//   "大家可以走了" (an @name, then a thanks, then the words that let it go).
const GO_OTHER: &str = concat!(
    r"(?:du\s+kannst|Sie\s+können)\s+(?:jetzt\s+)?gehen|tu\s+peux\s+(?:partir|y\s+aller)|",
    r"vous\s+pouvez\s+(?:partir|y\s+aller)|(?:ya\s+)?puedes\s+irte|(?:ya\s+)?puede\s+irse|",
    r"(?:você\s+)?(?:já\s+)?pode\s+ir(?:\s+embora)?|(?:もう)?(?:帰って|抜けて|退出して)",
    r"(?:いい|大丈夫|ください)(?:です(?:よ)?)?|もう大丈夫(?:です(?:よ)?)?|",
    r"(?:이제\s*)?(?:가도|나가도|가셔도)\s*(?:돼요|돼|됩니다|좋아요|좋아)|",
    r"(?:你)?(?:现在)?可以(?:走|离开)了|(?:तुम|आप)\s+जा\s+सकते\s+(?:हो|हैं)",
);
const THANKS_OTHER: &str = concat!(
    r"(?:danke|vielen\s+dank|merci|gracias|obrigad[oa]|ありがとう(?:ございます)?|",
    r"고마워(?:요)?|감사합니다|谢谢|धन्यवाद|शुक्रिया)\s*[,，、!！]?\s*",
);
const ALL_OTHER: &str = concat!(
    r"\b(?:ihr\s+(?:alle\s+)?könnt|alle\s+können)\s+(?:jetzt\s+)?gehen\b|",
    r"\bihr\s+könnt\s+(?:jetzt\s+)?alle\s+gehen\b|",
    r"\bvous\s+pouvez\s+tous\s+partir\b|\btout\s+le\s+monde\s+peut\s+partir\b|",
    r"\b(?:todos\s+)?(?:pueden|podéis)\s+(?:irse|iros)(?:\s+todos)?\b|\btodos\s+pueden\s+irse\b|",
    r"\b(?:vocês|todos)\s+(?:já\s+)?podem\s+ir\b|",
    r"(?:皆さん|みなさん|みんな|全員)(?:、)?(?:もう)?(?:帰って|抜けて|退出して)(?:いい|大丈夫|ください)",
    r"(?:です(?:よ)?)?|",
    r"(?:여러분|모두)\s*(?:이제\s*)?(?:가도|나가도|가셔도)\s*(?:돼요|돼|됩니다|좋아요|좋아)|",
    r"(?:大家|你们)(?:都)?(?:现在)?可以(?:走|离开)了|",
    r"(?:आप|तुम)\s+(?:सब|सभी)\s+जा\s+सकते\s+(?:हो|हैं)|सभी\s+जा\s+सकते\s+हैं",
);

// What a text is searched for: a pattern, and one that is quick and finds at least all that has it (a long message is
//   read many times over by a pattern that looks around, and most messages have nothing of it).
struct Words {
    near: Lazy,
    is: Lazy,
}

impl Words {
    const fn new(near: fn() -> Re, is: fn() -> Re) -> Self {
        Words {
            near: Lazy::new(near),
            is: Lazy::new(is),
        }
    }

    fn is_in(&self, text: &str) -> bool {
        self.near.is_in(text) && self.is.is_in(text)
    }

    // Returns: Each name the pattern finds in ``text`` (its first group).
    fn names<'t>(&self, text: &'t str) -> Vec<&'t str> {
        if !self.near.is_in(text) {
            return vec![];
        }
        self.is.all(text).iter().map(|m| m.text(1)).collect()
    }

    // Returns: ``text`` with a space for each of what the pattern finds.
    fn gone(&self, text: &str) -> String {
        if self.near.is_in(text) {
            self.is.swap(text, " ")
        } else {
            text.into()
        }
    }
}

const GO_NEAR: &str = r"(?:can|may)\s+(?:all\s+)?(?:go|leave)";

static MORE_IS: Lazy = Lazy::new(|| Re::new(MORE, "i"));
static MORE_OTHER_IS: Words = Words::new(
    || {
        let each = MORE_OTHER.iter().map(|p| p.replace(' ', r"\s+"));
        Re::new(&each.collect::<Vec<_>>().join("|"), "i")
    },
    || Re::new(&text_words::phrases(MORE_OTHER), "i"),
);
static LEAVE_ONE: Words = Words::new(
    || Re::new(GO_NEAR, "i"),
    || {
        let go = format!(r"(?:you\s+can|you\s+may|can|may)\s+(?:go{NOT_ON}|leave)(?:\s+now)?");
        let thanks = r"(?:thanks,?\s*|thank you,?\s*)?";
        let name = r"(?<![\w@])@([^\W\d_][\w-]*)\s*[,:]?\s*";
        Re::new(&format!(r"{name}{thanks}{go}\b"), "i")
    },
);
static LEAVE_ALL: Words = Words::new(
    || Re::new(GO_NEAR, "i"),
    || {
        let all = r"\b(?:every(?:one|body)|all of you|you all|the agents)\s*,?\s*(?:can|may)\s+(?:all\s+)?";
        let to = format!(r"(?:go{NOT_ON}|leave)\b");
        Re::new(&format!(r"{all}{to}|\byou\s+can\s+all\s+{to}"), "i")
    },
);
static LEAVE_ONE_OTHER: Words = Words::new(
    || Re::new(GO_OTHER, "i"),
    || {
        let name = r"(?<![\w@])@([^\W\d_][\w-]*)\s*[,:，、]?\s*";
        Re::new(&format!(r"{name}(?:{THANKS_OTHER})?(?:{GO_OTHER})"), "i")
    },
);
static LEAVE_ALL_OTHER: Words = Words::new(
    || Re::new(&ALL_OTHER.replace(r"\b", ""), "i"),
    || Re::new(ALL_OTHER, "i"),
);

// ----------------------------------------------------------------- the person's own words

// Returns: ``text`` without its quoted run output: everything from the first OPEN to the last CLOSE after it (to the
//   end when there is none), so markers inside the quote change nothing.
pub fn own(text: &Text) -> Text {
    let all = text.as_ref();
    let Some(start) = chars::find(all, OPEN.as_bytes()) else {
        return text.clone();
    };
    let end = memchr::memmem::rfind(all, CLOSE.as_bytes()).filter(|end| *end >= start);
    let tail = end.map_or(&[][..], |end| &all[end + CLOSE.len()..]);
    say!(&all[..start], tail)
}

#[pyfunction]
fn own_words(said: &Any<'_>) -> PyResult<Text> {
    Ok(own(&text(said)?))
}

// Returns: Where ``text`` says @all, in bytes. As with any @name, "me@all.com", "@all-hands" and a plain "all" are
//   not one.
pub fn everyone_in(text: &Text) -> Vec<usize> {
    let text = text.as_ref();
    let mut out = vec![];
    for at in memchr::memchr_iter(b'@', text) {
        let Some(name) = text.get(at + 1..at + 1 + EVERYONE.len()) else {
            break;
        };
        let after = &text[at + 1 + EVERYONE.len()..];
        let on = |c: u32| chars::is_word(c) || c == 0x2d;
        if name.eq_ignore_ascii_case(EVERYONE.as_bytes())
            && (after.is_empty() || !on(chars::first(after).0))
            && !(at > 0 && before_name(&text[..at]))
        {
            out.push(at);
        }
    }
    out
}

// Returns: Whether the last character of ``text`` keeps an @ after it from beginning a name.
fn before_name(text: &[u8]) -> bool {
    let c = chars::first(chars::end(text, 1)).0;
    chars::is_word(c) || c == 0x40
}

// Returns: Where the person's own words in ``text`` say @all, after those words themselves: (words, [places]).
#[pyfunction]
fn everyone_at(said: &Any<'_>) -> PyResult<(Text, Vec<usize>)> {
    let words = own(&text(said)?);
    let at = everyone_in(&words);
    let at = at.iter().map(|i| chars::len(&words.as_ref()[..*i]));
    let at = at.collect();
    Ok((words, at))
}

// Returns: ``text`` with the @ taken off each @all.
pub fn no_one(text: &Text) -> Text {
    let (mut out, mut from) = (Text::default(), 0);
    for at in everyone_in(text) {
        out.push(&text.as_ref()[from..at]);
        from = at + 1;
    }
    out.push(&text.as_ref()[from..]);
    out
}

#[pyfunction]
fn not_everyone(said: &Any<'_>) -> PyResult<Text> {
    Ok(no_one(&text(said)?))
}

// Returns: ``text`` as the patterns of other languages read it (harness.runtime.text_words.plain).
fn even(text: &str) -> String {
    crate::pyre::normal("NFKC", text).replace(['’', '‘'], "'")
}

// Returns: Whether the person asked for more than REPLY_CAP agent replies ("everyone", "all of you", or the same in
//   another language of Haskap's page; or naming more agents than the cap).
#[pyfunction]
#[pyo3(signature = (text, named = 0))]
fn asks_for_more(text: &Any<'_>, named: i64) -> PyResult<bool> {
    let text = said(text)?;
    Ok(MORE_IS.is_in(&text) || MORE_OTHER_IS.is_in(&even(&text)) || named > REPLY_CAP as i64)
}

// ----------------------------------------------------------------- topics

static SMALL: LazyLock<HashSet<&str>> =
    LazyLock::new(|| STOP.split(' ').chain(STOP_OTHER.split(' ')).collect());

// Returns: The words of ``text`` that say something, each cut to its stem (its first five letters, accents dropped:
//   "failure" and "failures" are one word, "fail" its own), without the small words of any language.
pub fn stems_of(text: &str) -> HashSet<String> {
    let mut out = HashSet::new();
    for w in text_words::words(text) {
        let w = latin_folded(&w);
        // (Chinese, Japanese and Korean come as pairs of characters: each is a word of its own.)
        let pair = is_cjk(&w);
        if (pair || w.chars().nth(2).is_some()) && !SMALL.contains(w.as_ref()) {
            let kept = if pair { &w } else { crate::py::cut(&w, 5) };
            out.insert(kept.into());
        }
    }
    out
}

#[pyfunction]
fn stems(text: &Any<'_>) -> PyResult<HashSet<String>> {
    Ok(stems_of(&said(text)?))
}

// Returns: Whether what has the stems ``got`` is about what has the stems ``want``: one of these is in it, or begins
//   as one of four letters and more does.
fn shares(want: &HashSet<String>, got: &HashSet<String>) -> bool {
    let begins = |w: &str| {
        let four = crate::py::cut(w, 4);
        w.chars().nth(3).is_some() && got.iter().any(|g| g.starts_with(four))
    };
    want.iter().any(|w| got.contains(w) || begins(w))
}

// Returns: Whether ``text`` is about ``topic``.
#[pyfunction]
fn about(topic: &Any<'_>, text: &Any<'_>) -> PyResult<bool> {
    let want = stems(topic)?;
    Ok(!want.is_empty() && shares(&want, &stems(text)?))
}

// Returns: Of each of ``topics``, whether ``text`` is about it.
#[pyfunction]
fn about_each(topics: Vec<Bound<'_, PyAny>>, text: &Any<'_>) -> PyResult<Vec<bool>> {
    if topics.is_empty() {
        return Ok(vec![]);
    }
    let got = stems(text)?;
    let each = topics.iter().map(|t| Ok(shares(&stems(t)?, &got)));
    each.collect()
}

// ----------------------------------------------------------------- the brief

// Returns: What agent ``aid``'s brief says of the group in the chat of record ``doc``, ``have`` being the agents here
//   with their areas (harness.haskap_agents.floor.brief_part).
#[pyfunction]
fn brief_part(doc: &Dict<'_>, aid: &str, have: Vec<Dict<'_>>) -> PyResult<Text> {
    let mut cards = vec![];
    for c in items_at(doc, "cards")? {
        if let Some(c) = as_dict(&c)
            && some(&c, "failed")?.is_none()
        {
            cards.push(c);
        }
    }
    let mut last: HashMap<Text, &Dict<'_>> = HashMap::new();
    for c in &cards {
        last.insert(text_at(c, "guest")?, c);
    }
    // (With many agents here each other's last point is cut shorter, so the brief stays short.)
    let keep = if have.len() <= 5 { 300 } else { 140 };
    let mut out = say!("Who else is here, each with its area:");
    let (mut alone, mut mine) = (true, Text::default());
    for c in &have {
        let (id, topic) = (super::say::at(c, "id")?, word(c, "topic")?);
        if is(&id, aid) {
            if mine.is_empty() {
                mine = topic;
            }
            continue;
        }
        alone = false;
        out.push(say!("\n- ", word(c, "name")?, " (", topic, ")"));
        if let Some(said) = last.get(&string(&id)?) {
            let point = first(&text_at(said, "summary")?, keep);
            out.push(say!("; its last point: ", point));
        }
    }
    if alone {
        out.push("\n- No other agent is here.");
    }
    if !mine.is_empty() {
        out.push(say!(
            "\nYour area: ",
            mine,
            ". Speak from it; leave what is another's area to them."
        ));
    }
    let own = cards.iter().filter(|c| {
        let guest = c.get_item("guest").ok().flatten();
        guest.is_some_and(|g| is(&g, aid))
    });
    let own: Vec<_> = own.collect();
    if !own.is_empty() {
        out.push("\nWhat you said earlier in this conversation:");
    }
    for c in &own[own.len().saturating_sub(3)..] {
        let points = join("; ", &super::say::texts(c, "points")?);
        let verdict = there(c, "verdict")?.map_or_else(|| Ok("None".into()), |v| string(&v))?;
        let said = first(&text_at(c, "summary")?, 300);
        out.push(say!("\n- (", verdict, ") ", said));
        if !points.is_empty() {
            out.push(say!(" Points: ", first(&points, 300)));
        }
    }
    out.push(
        "\nChanges to the run go through Haskap: suggest them; Haskap proposes them and the \
         person applies them. You never edit the plan.",
    );
    Ok(out)
}

// ----------------------------------------------------------------- leaving

// Who each word of a text stands for: (the word, the agent's id, what was written).
type Who = Vec<(String, Text, Text)>;

// Returns: ``text`` with each @ name of an agent in the chat of record ``doc`` replaced by a plain ASCII word of its
//   own ("@agentn0"), so the patterns above read any agent's name (one of several words, or in any script), and who
//   each word is.
fn by_number(doc: &Dict<'_>, said: &Any<'_>) -> PyResult<(Text, Who)> {
    let said = composed(&text(said)?);
    let mut here = HashSet::new();
    for g in items_at(doc, "guests")? {
        here.insert(text_at(&super::say::dict_of(g)?, "id")?);
    }
    let people = all_in(doc)?;
    let (mut out, mut at, mut who) = (Text::default(), 0, Who::new());
    for c in calls(&said, &people) {
        let id = &people[c.who].get().id;
        let (start, end) = c.bytes;
        if here.contains(id) && start >= at {
            let word = format!("@agentn{}", who.len());
            out.push(&said.as_ref()[at..start]);
            out.push(&word);
            who.push((word, id.clone(), Text::part(&said.as_ref()[start..end])));
            at = end;
        }
    }
    out.push(&said.as_ref()[at..]);
    Ok((out, who))
}

// Returns: The guest ids ``text`` lets go, and whether it lets everyone go (harness.haskap_agents.floor.leaves).
#[pyfunction]
fn leaves(doc: &Dict<'_>, text: &Any<'_>) -> PyResult<(Vec<Text>, bool)> {
    let py = doc.py();
    let (numbered, who) = by_number(doc, text)?;
    let (_, [text]) = Halves::of([numbered.clone().into_pyobject(py)?.as_any()])?;
    let everyone = || -> PyResult<_> {
        let each = items_at(doc, "guests")?.into_iter();
        let each = each.map(|g| word(&super::say::dict_of(g)?, "id"));
        Ok((each.collect::<PyResult<_>>()?, true))
    };
    let plain = even(&text);
    if LEAVE_ALL.is_in(&text) || LEAVE_ALL_OTHER.is_in(&plain) {
        return everyone();
    }
    let mut out: Vec<Text> = vec![];
    for name in [LEAVE_ONE.names(&text), LEAVE_ONE_OTHER.names(&plain)].concat() {
        let n = crate::pyre::lower(name);
        if n == EVERYONE && !everyone_in(&own(&numbered)).is_empty() {
            return everyone();
        }
        let found = who.iter().find(|(w, _, _)| w[1..] == n);
        if let Some((_, id, _)) = found.filter(|(_, id, _)| !id.is_empty() && !out.contains(id)) {
            out.push(id.clone());
        }
    }
    Ok((out, false))
}

// Returns: ``text``, said in the chat of record ``doc``, without the words that let agents go ("@critic you can go. And
//   X?" -> "And X?"), for what the message asks beyond that.
#[pyfunction]
fn without_leaves(doc: &Dict<'_>, text: &Any<'_>) -> PyResult<Text> {
    let py = doc.py();
    let (text, who) = by_number(doc, text)?;
    let (halves, [text]) = Halves::of([text.into_pyobject(py)?.as_any()])?;
    let mut t = LEAVE_ALL.gone(&LEAVE_ONE.gone(&text));
    let plain = even(&t);
    if LEAVE_ALL_OTHER.is_in(&plain) || LEAVE_ONE_OTHER.is_in(&plain) {
        t = LEAVE_ALL_OTHER.gone(&LEAVE_ONE_OTHER.gone(&plain));
    }
    let mut t: Vec<u8> = halves.back(py, &t)?.extract::<Text>()?.as_ref().into();
    for (word, _, written) in who.iter().rev() {
        t = chars::replace(&t, word.as_bytes(), written.as_ref());
    }
    let t = chars::flat(&t);
    let gone = || chars::one_of(" .,;:!");
    Ok(Text::part(chars::rstrip(chars::lstrip(&t, gone()), gone())))
}

// What harness/haskap_agents/floor.py calls.
#[pymodule(name = "floor")]
pub mod part {
    #[pymodule_export]
    use super::{
        about, about_each, asks_for_more, brief_part, everyone_at, leaves, not_everyone, own_words,
        stems, without_leaves,
    };
    #[pymodule_export]
    const REPLY_CAP: usize = super::REPLY_CAP;
    #[pymodule_export]
    const OPEN: &str = super::OPEN;
    #[pymodule_export]
    const CLOSE: &str = super::CLOSE;
}
