// harness/platform/shared/native/src/voice/call_words.rs
// Purpose: What the person says on a voice call read as a command ("approve it", "raise the limit to 7
//   dollars", "move tests to PC 2"), strictly: a whole short command, never a guess; in English all of them, in
//   the call's other languages the most common ones; and as a clear yes or a clear no in any of them (de, es,
//   fr, pt, hi, ja, ko, zh).
// Used by: harness/voice/call_actions.py, whose header says what becomes of a command.

use std::collections::HashMap;
use std::sync::LazyLock;

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::checks::plain_digits;
use crate::pyre::{Halves, Lazy, Re, escaped, is_digit, is_word, lower, normal, one_line, strip};

macro_rules! patterns {
    ($($name:ident = $pattern:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| Re::new($pattern, ""));)*
    };
}

patterns! {
    // Words before and after a command that change nothing ("okay Haskap, approve it please").
    HEAD = concat!(
        r"^(?:(?:ok(?:ay)?|so|right|alright|all right|well|hey|yes|yeah|now|then|",
        r"haskap|please|and|great|good|perfect|cool|nice|(?:that |it )?looks good|",
        r"sounds good)[\s,.!]+)*",
        r"(?:(?:can|could|would|will) you\s+|go ahead and\s+|let'?s\s+|",
        r"i want you to\s+|i'?d like you to\s+|please\s+)*"
    );
    TAIL = concat!(
        r"(?:[\s,]+(?:please|now|then|for me|thanks|thank you|haskap|right now))*",
        r"[\s.!?]*$"
    );
    RAISE_LIMIT = concat!(
        r"(?:raise|increase|up|bump|lift|set|make|put)(?: up)? (?:the |its |it'?s |my |your )?",
        r"(?:spending |run'?s? |money )?(?:limit|cap|budget|maximum)(?: (?:up )?(?:to|at))? ",
        r"(.+)|(?:raise|increase|bump) it(?: up)? to (.+)"
    );
    MOVE_STEP = concat!(
        r"(?:move|put|send|shift|run) (?:the )?([\w .'’-]+?)(?: step)? ",
        r"(?:to|on|onto|over to) (?:the )?([\w .'’-]+)"
    );
    STOP_RUN = r"(?:stop|end|cancel|kill|halt|abort) (?:the |this |that )?run";
    PAUSE_RUN = r"pause(?: (?:it|the run|this run|that run))?";
    MERGE = concat!(
        r"merge(?: (?:it|that|this|the (?:pull request|pr|change|branch)|",
        r"(?:pull request |pr )?(?:number )?#?\d+))?"
    );
    FIX = concat!(
        r"(?:fix|repair) (?:it|that|this|the (?:check|checks|test|tests|failure|",
        r"conflict|problem|pull request|pr))(?: and try again)?|",
        r"try (?:it )?again"
    );
    APPROVE = concat!(
        r"(?:approve|accept)(?: (?:it|this|that|them|the ",
        r"(?:run|change|changes|step|plan|pull request|pr|result|work)))?"
    );
    GO_ON = concat!(
        r"go on|carry on|continue|keep going|move on|resume(?: (?:it|the run))?|",
        r"let it (?:go on|continue|carry on|run|keep going)|",
        r"go on (?:with it|to the next step)"
    );
    // Words before and after a command in the other languages that change nothing ("bitte", "por favor",
    // "s'il vous plaît", "请", "吧").
    HEAD_X = concat!(
        r"^(?:(?:okay|ok|bitte|por favor|s'il (?:te|vous) plait|kripya)[\s,]+|",
        r"(?:请|कृपया|ハスカップ|하스캅)[\s,、，]*)*"
    );
    TAIL_X = concat!(
        r"(?:[\s,]+(?:bitte|por favor|s'il (?:te|vous) plait|jetzt|maintenant|",
        r"ahora|agora|kripya)|[\s,、，]*(?:कृपया|प्लीज़|プリーズ|吧))*$"
    );
    DOLLARS = r"\b(?:us |u\.s\. )?(?:dollars?|bucks|usd)\b";
    AMOUNT = r"\d{1,4}(?:\.\d{1,2})?";
    GAP = r"[\s-]+";
    // Haskap's name as the speech-to-text writes it in each script, left out of an answer.
    NAME = r"\bhaskap\b|ハスカップ|하스캅|हैस्कैप|哈斯卡普";
}

const YES: &str = concat!(
    r"yes|yeah|yep|yup|yes please|sure|sure thing|of course|ok|okay|do it|go ahead|",
    r"go for it|please do|correct|that'?s right|right|absolutely|definitely|confirm|",
    r"confirmed|i do|you may|please"
);
const NO: &str = concat!(
    r"no|nope|nah|no thanks|no thank you|don'?t|do not|don'?t do it|cancel|cancel it|",
    r"stop|not now|not yet|wait|hold on|never mind|nevermind|forget it|leave it"
);
// A clear yes and a clear no in each other language the call speaks (harness.ui.words: de, es, fr, pt, hi, ja,
// ko, zh), each a whole answer or a part of one ("ja, bitte", "はい、お願いします"). Only words that mean yes (or
// no) on their own: none that can also mean "no thanks" or "maybe" (ja いいです, 大丈夫; ko 괜찮아요; fr c'est bon;
// pt pode ser; hi जी alone, also "pardon?"), and a no that holds a yes word ("जी नहीं", "बिलकुल नहीं", "不可以")
// is a no phrase of its own. Written with accents: read as folded reads what was said.
const YES_X: &[&str] = &[
    // German
    "ja",
    "jawohl",
    "jap",
    "jep",
    "ja bitte",
    "ja gerne",
    "genau",
    "klar",
    "na klar",
    "sicher",
    "gerne",
    "gern",
    "bitte",
    "mach das",
    "mach es",
    "mach's",
    "machs",
    "mach das bitte",
    "mach mal",
    "machen sie das",
    "los",
    "leg los",
    "in ordnung",
    "einverstanden",
    "richtig",
    "stimmt",
    "auf jeden fall",
    "natürlich",
    "selbstverständlich",
    "bestätigt",
    "ich bestätige",
    // French
    "oui",
    "ouais",
    "ouaip",
    "oui merci",
    "s'il vous plaît",
    "s'il te plaît",
    "bien sûr",
    "d'accord",
    "vas-y",
    "allez-y",
    "fais-le",
    "faites-le",
    "exactement",
    "volontiers",
    "absolument",
    "tout à fait",
    "entendu",
    "je confirme",
    "confirmé",
    "si",
    // Spanish
    "sí",
    "claro",
    "claro que sí",
    "por supuesto",
    "vale",
    "dale",
    "adelante",
    "hazlo",
    "de acuerdo",
    "está bien",
    "correcto",
    "exacto",
    "venga",
    "por favor",
    "sí por favor",
    "confirmo",
    "desde luego",
    // Portuguese
    "sim",
    "pode",
    "pode sim",
    "pode fazer",
    "pode ir",
    "com certeza",
    "isso",
    "isso mesmo",
    "certo",
    "faça",
    "faça isso",
    "faz isso",
    "vai em frente",
    "tá bom",
    "está bem",
    "beleza",
    "claro que sim",
    "confirmo",
    // Hindi (and as Whisper writes it in Latin letters)
    "हाँ",
    "हां",
    "हाँ जी",
    "हां जी",
    "जी हाँ",
    "जी हां",
    "ठीक है",
    "बिलकुल",
    "बिल्कुल",
    "ज़रूर",
    "जरूर",
    "करो",
    "कर दो",
    "कीजिए",
    "कर दीजिए",
    "हाँ करो",
    "हां करो",
    "सही है",
    "haan",
    "haan ji",
    "ji haan",
    "theek hai",
    "thik hai",
    "bilkul",
    "zaroor",
    "kar do",
    // Japanese
    "はい",
    "ええ",
    "うん",
    "お願いします",
    "お願い",
    "どうぞ",
    "やって",
    "やってください",
    "そうして",
    "そうしてください",
    "了解",
    "了解です",
    "オッケー",
    "もちろん",
    "進めて",
    "進めてください",
    "承知しました",
    // Korean
    "네",
    "예",
    "응",
    "그래",
    "그래요",
    "좋아",
    "좋아요",
    "좋습니다",
    "해",
    "해 줘",
    "해줘",
    "해 주세요",
    "해주세요",
    "그렇게 해",
    "그렇게 해 줘",
    "그렇게 해 주세요",
    "물론",
    "물론이죠",
    "부탁해요",
    "진행해",
    "진행해 주세요",
    "맞아요",
    "맞아",
    // Chinese
    "是",
    "是的",
    "好",
    "好的",
    "好啊",
    "行",
    "可以",
    "对",
    "对的",
    "没问题",
    "当然",
    "确定",
    "请",
    "做吧",
    "去做吧",
    "同意",
    "嗯好",
];
const NO_X: &[&str] = &[
    // German
    "nein",
    "nee",
    "nö",
    "ne",
    "nein danke",
    "nicht",
    "nicht jetzt",
    "noch nicht",
    "lieber nicht",
    "bitte nicht",
    "stopp",
    "halt",
    "warte",
    "moment",
    "abbrechen",
    "lass es",
    "lass das",
    "vergiss es",
    "mach das nicht",
    "auf keinen fall",
    // French
    "non",
    "non merci",
    "pas maintenant",
    "pas encore",
    "attends",
    "attendez",
    "arrête",
    "arrêtez",
    "annule",
    "annulez",
    "laisse tomber",
    "laissez tomber",
    "ne le fais pas",
    "ne le faites pas",
    "surtout pas",
    // Spanish
    "no gracias",
    "no lo hagas",
    "espera",
    "para",
    "detente",
    "cancela",
    "cancelar",
    "todavía no",
    "aún no",
    "ahora no",
    "déjalo",
    "olvídalo",
    "mejor no",
    // Portuguese
    "não",
    "não obrigado",
    "não obrigada",
    "agora não",
    "ainda não",
    "espere",
    "espera aí",
    "pare",
    "cancele",
    "cancela",
    "deixa",
    "deixa pra lá",
    "esquece",
    "não faça isso",
    "melhor não",
    // Hindi
    "नहीं",
    "नही",
    "ना",
    "जी नहीं",
    "नहीं जी",
    "मत करो",
    "मत कीजिए",
    "रुको",
    "रुकिए",
    "रुक जाओ",
    "अभी नहीं",
    "रहने दो",
    "रद्द करो",
    "बिलकुल नहीं",
    "बिल्कुल नहीं",
    "ठहरो",
    "nahi",
    "nahin",
    "ji nahi",
    "mat karo",
    "ruko",
    "abhi nahi",
    "rehne do",
    // Japanese
    "いいえ",
    "いや",
    "いえ",
    "やめて",
    "やめてください",
    "だめ",
    "ダメ",
    "待って",
    "待ってください",
    "ちょっと待って",
    "ううん",
    "いいや",
    "キャンセル",
    "しないで",
    "やらないで",
    "まだ",
    "結構です",
    // Korean
    "아니",
    "아니요",
    "아니오",
    "아뇨",
    "아니야",
    "싫어",
    "싫어요",
    "하지 마",
    "하지마",
    "하지 마세요",
    "그만",
    "그만해",
    "그만하세요",
    "멈춰",
    "취소",
    "잠깐",
    "잠깐만",
    "잠깐만요",
    "아니에요",
    "아닙니다",
    "기다려",
    "기다려 주세요",
    "나중에",
    "안 돼",
    "안돼",
    "안 해",
    "됐어요",
    "됐어",
    // Chinese
    "不",
    "不是",
    "不要",
    "请不要",
    "不用",
    "不行",
    "不可以",
    "不好",
    "别",
    "算了",
    "取消",
    "等等",
    "等一下",
    "停",
    "先别",
    "还不要",
];

// The commands the strict reading knows in each other language the call speaks: the most common ones only, each a
// whole short phrase as it is said (with the ones the call's own sentences quote: "Say “genehmige es” first"). A
// limit, a step to move, or anything longer goes to Haskap's turn (its ask_to_do tool).
const COMMANDS_X: &[(&str, &[&str])] = &[
    (
        "approve",
        &[
            "genehmigen",
            "genehmige",
            "genehmige es",
            "genehmige das",
            "genehmigen sie es",
            "freigeben",
            "gib es frei",
            "approuver",
            "approuve",
            "approuvez",
            "approuve-le",
            "approuvez-le",
            "approuve ça",
            "valider",
            "valide",
            "validez",
            "valide-le",
            "validez-le",
            "aprobar",
            "aprueba",
            "apruébalo",
            "apruébala",
            "aprueba eso",
            "aprovar",
            "aprova",
            "aprove",
            "aprova isso",
            "aprove isso",
            "pode aprovar",
            "स्वीकृत करो",
            "स्वीकृत करें",
            "स्वीकृत कर दो",
            "मंज़ूर करो",
            "मंजूर करो",
            "अप्रूव करो",
            "approve karo",
            "承認",
            "承認して",
            "承認してください",
            "承認お願いします",
            "승인",
            "승인해",
            "승인해 줘",
            "승인해 주세요",
            "승인하세요",
            "批准",
            "批准它",
            "批准吧",
            "请批准",
            "通过",
            "通过吧",
        ],
    ),
    (
        "go_on",
        &[
            "weiter",
            "mach weiter",
            "weitermachen",
            "fortsetzen",
            "setz fort",
            "setze fort",
            "continue",
            "continuez",
            "continuer",
            "reprends",
            "reprenez",
            "continúa",
            "continuar",
            "sigue",
            "seguir",
            "reanuda",
            "reanudar",
            "continue",
            "continua",
            "continuar",
            "siga",
            "segue",
            "retome",
            "retoma",
            "जारी रखो",
            "जारी रखें",
            "आगे बढ़ो",
            "आगे बढ़ें",
            "continue karo",
            "続けて",
            "続けてください",
            "続行",
            "続行して",
            "再開",
            "再開して",
            "계속",
            "계속해",
            "계속해 줘",
            "계속해 주세요",
            "계속하세요",
            "재개",
            "재개해",
            "继续",
            "继续吧",
            "继续运行",
        ],
    ),
    (
        "fix",
        &[
            "beheben",
            "behebe es",
            "behebe das",
            "reparier es",
            "repariere es",
            "corriger",
            "corrige",
            "corrigez",
            "corrige-le",
            "corrigez-le",
            "corrige ça",
            "corregir",
            "corrige",
            "corrígelo",
            "arréglalo",
            "corrigir",
            "corrija",
            "corrige",
            "corrija isso",
            "conserte",
            "conserta",
            "ठीक करो",
            "ठीक करें",
            "इसे ठीक करो",
            "इसे ठीक करें",
            "ठीक कर दो",
            "fix karo",
            "修正して",
            "修正してください",
            "直して",
            "直してください",
            "고쳐",
            "고쳐 줘",
            "고쳐 주세요",
            "수정해",
            "수정해 줘",
            "수정해 주세요",
            "修复",
            "修复它",
            "修复吧",
            "修一下",
        ],
    ),
    (
        "merge",
        &[
            "mergen",
            "merge es",
            "merge den pull-request",
            "zusammenführen",
            "führ ihn zusammen",
            "fusionner",
            "fusionne",
            "fusionnez",
            "fusionne-la",
            "fusionnez-la",
            "fusionnez la pull request",
            "fusionne la pull request",
            "fusionar",
            "fusiona",
            "fusiónala",
            "fusiona la pull request",
            "mesclar",
            "mescla",
            "mescle",
            "mescle o pull request",
            "faz o merge",
            "faça o merge",
            "मर्ज करो",
            "मर्ज करें",
            "मर्ज कर दो",
            "merge karo",
            "マージ",
            "マージして",
            "マージしてください",
            "プルリクエストをマージして",
            "병합",
            "병합해",
            "병합해 줘",
            "병합해 주세요",
            "머지해",
            "머지해 줘",
            "合并",
            "合并吧",
            "合并它",
            "合并拉取请求",
        ],
    ),
    (
        "stop_run",
        &[
            "stopp den lauf",
            "stoppe den lauf",
            "lauf stoppen",
            "brich den lauf ab",
            "lauf abbrechen",
            "beende den lauf",
            "arrête l'exécution",
            "arrêtez l'exécution",
            "arrêter l'exécution",
            "detén la ejecución",
            "deten la ejecucion",
            "para la ejecución",
            "detener la ejecución",
            "cancela la ejecución",
            "pare a execução",
            "para a execução",
            "parar a execução",
            "cancele a execução",
            "रन रोको",
            "रन रोकें",
            "रन रोक दो",
            "रन बंद करो",
            "रन बंद करें",
            "実行を停止",
            "実行を停止して",
            "実行を停止してください",
            "実行を止めて",
            "実行を止めてください",
            "실행 중지",
            "실행 중지해",
            "실행 중지해 줘",
            "실행을 중지해",
            "실행을 중지해 줘",
            "실행을 중지해 주세요",
            "실행 멈춰",
            "실행을 멈춰",
            "停止运行",
            "停止这次运行",
            "终止运行",
        ],
    ),
    (
        "pause_run",
        &[
            "pausieren",
            "pausiere",
            "pausiere den lauf",
            "lauf pausieren",
            "pausiere es",
            "pause",
            "mets en pause",
            "mettez en pause",
            "mets l'exécution en pause",
            "mettez l'exécution en pause",
            "pausa",
            "pausar",
            "pausa la ejecución",
            "pausar la ejecución",
            "pausa a execução",
            "pause a execução",
            "pausar a execução",
            "रन पॉज़ करो",
            "रन पॉज़ करें",
            "पॉज़ करो",
            "पॉज़ करें",
            "रन रोककर रखो",
            "一時停止",
            "一時停止して",
            "一時停止してください",
            "実行を一時停止",
            "実行を一時停止して",
            "実行を一時停止してください",
            "일시 중지",
            "일시 중지해",
            "일시 중지해 줘",
            "일시 중지해 주세요",
            "실행 일시 중지",
            "실행을 일시 중지해",
            "실행을 일시 중지해 줘",
            "실행을 일시 중지해 주세요",
            "暂停",
            "暂停吧",
            "暂停运行",
        ],
    ),
];

// Returns: Whether ``c`` is of a script written with no spaces between words (Han, kana).
fn is_cjk(c: char) -> bool {
    matches!(c,
        '\u{3040}'..='\u{30ff}' | '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}'
        | '\u{f900}'..='\u{faff}' | '\u{ff66}'..='\u{ff9f}')
}

// The ends of a sentence stripped before reading it.
fn is_end(c: char) -> bool {
    " .!?,。！？、，…¡¿।".contains(c)
}

// Returns: ``text`` with the accents of Latin letters taken off ("sí" -> "si", "não" -> "nao"), every other script
//   as it is (Devanagari's marks, kana's voicing kept), in NFC.
fn folded(text: &str) -> String {
    let (mut out, mut after_letter) = (String::with_capacity(text.len()), false);
    for c in normal("NFD", text).chars() {
        if after_letter && ('\u{300}'..='\u{36f}').contains(&c) {
            continue;
        }
        after_letter = c.is_ascii_alphabetic();
        out.push(c);
    }
    normal("NFC", &out).into_owned()
}

fn plain(text: &str) -> String {
    let text = lower(text).replace('’', "'").replace(['“', '”'], "\"");
    folded(one_line(&text).trim_matches(is_end))
}

// Returns: The pattern of an answer that is wholly one or more of ``english`` (a pattern) and ``others`` (phrases,
//   between their words any run of spaces or commas: "nein, danke").
fn answers(english: &str, others: &[&str]) -> Re {
    let phrase = |p: &&str| {
        let words = folded(&lower(p));
        let words: Vec<String> = crate::py::words(&words).map(escaped).collect();
        words.join(r"[\s,]+")
    };
    let others: Vec<String> = others.iter().map(phrase).collect();
    let any = format!("(?:{english}|{})", others.join("|"));
    // (Between two parts: a pause, which is a space, or a comma or full stop of any of the languages, or, between
    // two Han or kana characters, nothing: "はいお願いします", "好的好的".)
    let cjk =
        "\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}\u{ff66}-\u{ff9f}";
    let gap = format!(r"(?:[\s,.!、，。！…¡।]+|(?<=[{cjk}])(?=[{cjk}]))");
    Re::new(&format!("^{any}(?:{gap}{any})*$"), "")
}

static YES_ALL: Lazy = Lazy::new(|| answers(YES, YES_X));
static NO_ALL: Lazy = Lazy::new(|| answers(NO, NO_X));

// Returns: ``phrase`` as the strict reading compares it: folded, lower case, without spaces when it has a letter of
//   a script that is not Latin ("실행 중지" and "실행중지" are one).
fn key(phrase: &str) -> String {
    let text = one_line(&folded(&lower(phrase).replace('’', "'")));
    if text.chars().any(|c| c > '\u{24f}') {
        return text.replace(' ', "");
    }
    text
}

static BY_PHRASE: LazyLock<HashMap<String, &str>> = LazyLock::new(|| {
    let each = COMMANDS_X.iter();
    let each = each.flat_map(|(action, phrases)| phrases.iter().map(|p| (key(p), *action)));
    each.collect()
});

// Returns: The words of ``text``, lower case: each run of letters, digits and apostrophes (a Devanagari word with
//   its marks), and each Han or kana character on its own (they are written with no spaces).
fn words(text: &str) -> Vec<String> {
    let mut out: Vec<String> = vec![];
    let mut open = false;
    for c in lower(text).chars() {
        let in_word = matches!(c, '\'' | '\u{900}'..='\u{97f}') || (c != '_' && is_word(c));
        if is_cjk(c) {
            out.push(c.into());
            open = false;
        } else if !in_word {
            open = false;
        } else if let Some(word) = out.last_mut().filter(|_| open) {
            word.push(c);
        } else {
            out.push(c.into());
            open = true;
        }
    }
    out
}

// Returns: About how many words ``text`` says (two Han or kana characters count as one).
fn word_count(text: &str) -> usize {
    let words = words(text);
    let cjk = words.iter().filter(|w| w.chars().all(is_cjk)).count();
    words.len() - cjk + cjk.div_ceil(2)
}

fn number(word: &str) -> Option<u64> {
    let ones = [
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
    ];
    let tens = [
        "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    ];
    let at = |words: &[&str]| words.iter().position(|w| *w == word).map(|at| at as u64);
    at(&ones)
        .map(|at| at + 1)
        .or(at(&tens).map(|at| at * 10 + 30))
}

// Returns: Dollars said as words or digits ("7", "$7.50", "seven dollars", "twenty five"), or None when it is not
//   an amount.
fn amount(text: &str) -> Option<f64> {
    let text = DOLLARS.swap(&plain(text).replace('$', " "), " ");
    let text = strip(&text);
    if AMOUNT.whole(text).is_some() {
        // (Digits of any script.)
        let ascii = text.chars().map(|c| {
            if is_digit(c) {
                plain_digits(&c.to_string())
            } else {
                c.into()
            }
        });
        return ascii.collect::<String>().parse().ok();
    }
    let (mut part, mut any) = (0u64, false);
    for word in GAP.split(text) {
        if word.is_empty() || word == "and" {
            continue;
        }
        any = true;
        part = match number(word)? {
            100 => part.max(1).saturating_mul(100),
            n => part.saturating_add(n),
        };
    }
    (any && part > 0).then_some(part as f64)
}

// A command as it was said.
struct Command {
    action: &'static str,
    // Words that are also everyday talk ("go on", "try again"): an action only when the run has something to go on
    // with (else it is talk, for Haskap's turn).
    soft: bool,
    // The amount a limit is raised to (none that was understood).
    limit: Option<Option<f64>>,
    // The step to move, and the machine.
    step: Option<(String, String)>,
}

// Returns: The action ``text`` says, read strictly as one whole short command, or None: anything else (a question
//   about merging, a longer sentence) goes to Haskap's turn as words. In the other languages the call speaks, only
//   whole phrases of COMMANDS_X.
fn command(text: &str) -> Option<Command> {
    let said = plain(text);
    if said.is_empty() || crate::py::words(&said).count() > 14 {
        return None;
    }
    let text = TAIL.swap(&HEAD.swap(&said, ""), "");
    let text = text.trim_matches([' ', ',', '.']);
    let simple = |action, soft| Command {
        action,
        soft,
        limit: None,
        step: None,
    };
    if let Some(m) = RAISE_LIMIT.whole(text) {
        let first = m.get(1).filter(|a| !a.is_empty());
        return Some(Command {
            limit: Some(amount(first.unwrap_or(m.text(2)))),
            ..simple("raise_limit", false)
        });
    }
    if let Some(m) = MOVE_STEP.whole(text) {
        let bare = |n| m.text(n).trim_matches([' ', '\'', '’']).to_string();
        let (step, machine) = (bare(1), bare(2));
        if ["it", "that", "this", "the run", "run"].contains(&step.as_str()) {
            return None;
        }
        return Some(Command {
            step: Some((step, machine)),
            ..simple("move_step", false)
        });
    }
    let rest: [(_, &Re); 6] = [
        ("stop_run", &STOP_RUN),
        ("pause_run", &PAUSE_RUN),
        ("merge", &MERGE),
        ("fix", &FIX),
        ("approve", &APPROVE),
        ("go_on", &GO_ON),
    ];
    if let Some((action, _)) = rest
        .iter()
        .find(|(_, pattern)| pattern.whole(text).is_some())
    {
        return Some(simple(
            action,
            *action == "go_on" || text.starts_with("try"),
        ));
    }
    let other = TAIL_X.swap(&HEAD_X.swap(&said, ""), "");
    let action = *BY_PHRASE.get(&key(other.trim_matches(is_end)))?;
    Some(simple(action, action == "go_on"))
}

// Returns: "yes", "no", or "" (unclear) for the person's answer to a question. Only a whole yes is a yes ("yes but
//   wait", "ja, aber warte", "はい、でも" are unclear), never a guess: a yes asked back ("Yes?", "はい？": "pardon?")
//   is unclear too.
fn answer(text: &str) -> &'static str {
    let asked = text.trim_end_matches([' ', '.', '!', '。', '！']);
    let asked = asked.ends_with(['?', '？']);
    let said = one_line(&NAME.swap(&plain(text), " "));
    let said = said.trim_matches(is_end);
    if YES_ALL.is_in(said) {
        return if asked { "" } else { "yes" };
    }
    if NO_ALL.is_in(said) { "no" } else { "" }
}

// What harness/voice/call_actions.py calls.
#[pymodule(name = "call_words")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn words<'py>(text: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let (halves, [read]) = Halves::of([text])?;
        let words = super::words(&read);
        words.iter().map(|w| halves.back(text.py(), w)).collect()
    }

    #[pyfunction]
    fn word_count(text: &Bound<'_, PyAny>) -> PyResult<usize> {
        Ok(super::word_count(&Halves::of([text])?.1[0]))
    }

    // Returns: The command as {"action", "soft"?, "usd"?, "step"?, "machine"?}, or None.
    #[pyfunction]
    fn parse<'py>(text: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let (halves, [read]) = Halves::of([text])?;
        let Some(said) = command(&read) else {
            return Ok(None);
        };
        let out = PyDict::new(text.py());
        out.set_item("action", said.action)?;
        if said.soft {
            out.set_item("soft", true)?;
        }
        if let Some(usd) = said.limit {
            out.set_item("usd", usd)?;
        }
        if let Some((step, machine)) = said.step {
            out.set_item("step", halves.back(text.py(), &step)?)?;
            out.set_item("machine", halves.back(text.py(), &machine)?)?;
        }
        Ok(Some(out))
    }

    #[pyfunction]
    fn answer(text: &Bound<'_, PyAny>) -> PyResult<&'static str> {
        Ok(super::answer(&Halves::of([text])?.1[0]))
    }
}
