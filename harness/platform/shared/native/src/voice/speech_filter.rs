// harness/platform/shared/native/src/voice/speech_filter.rs
// Purpose: What voice input leaves out of the text a speech model wrote: sounds that aren't words (tags such as
//   "[Music]", "*sighs*", "【音楽】", the model's own tokens, music notes, speaker marks) and lines the model makes
//   up in silence (a stock subtitle line that is the whole transcript of a quiet clip, a word repeated in a loop).
// Used by: harness/voice/speech_filter.py, which has the two switches and says when a clip is quiet.
//
// Sounds. Whisper was trained on subtitles, so for what is not speech it writes a caption: a short
// description in brackets ("[Music]", "[BLANK_AUDIO]", "(applause)", "[ Silence ]"), in
// full-width or CJK brackets in other languages ("【音楽】", "（拍手）", "［笑］"), between
// asterisks ("*sighs*"), music notes ("♪ ♪"), the TV captions' speaker change (">>") and the
// dialogue dash ("- Hello. - Hi."). Its special tokens ("<|endoftext|>", "<|nospeech|>",
// "<|en|>", timestamps "<|0.00|>") and whisper.cpp's ("[_BEG_]", "[_TT_123]") are left out too:
// sherpa-onnx 2.0's Whisper drops every token past its tokens.txt (all the special ones), and
// Parakeet writes plain words, but an owner's own model or another export may not. A bracketed
// group is a tag only when it stands on its own (at the start, or after a space or a mark, never
// straight after a letter: "foo(bar)", "file(s)") and holds at most TAG_CHARS characters with at
// least two letters, or none at all ("[ ]", "(…)", "[♪]"): "(555) 123", "(1)" and "(a)" stay.
// What is inside brackets is never what someone said aloud, so "I said (quietly) yes" becomes
// "I said yes". Japanese quotes 「」『』 are left out only when nothing but notes or marks is
// inside ("「♪」"); real quotes stay. When something was left out, the marks and spaces it leaves
// behind are tidied; text with no letter or digit left gives "".
//
// Made-up lines. On a near-silent clip Whisper often writes a line it learned from subtitle
// credits and video endings ("Thank you for watching!", "Subtitles by the Amara.org community",
// "ご視聴ありがとうございました", "you"). Such a line is left out only when it (or a run of such
// lines) is the whole transcript AND the clip was quiet: less than QUIET_SECONDS of it louder
// than QUIET_RMS. Saying "Thank you" out loud is still typed. A word repeated LOOP_MIN or more
// times in a row (Whisper's decoding loop: "so so so so so so") becomes one, loud or quiet.
// STOCK_LINES and CREDITS were drawn from the hallucinations documented for Whisper on silence and
// noise (the Whisper repository's discussions #679, #928 and #1783; Koenecke et al., "Careless
// Whisper", FAccT 2024; Barański et al. on Whisper ASR hallucinations induced by non-speech
// audio, ICASSP 2025, whose "Bag of Hallucinations" lists the most frequent ones),
// and from what the pinned Whisper base wrote here on 2026-11-21 for quiet noise in nine
// languages ("[Music]", "[Ambient]", "(音楽)", "( 字幕:J Chong )", "(끝)", "* Erinnersprache *",
// "A new video was uploaded on the channel.", "Je vous invite à vous en faire une autre vidéo.",
// "und", "y", a hyphen loop "A-b-b-b-b-b-b-"): tests/voice/test_speech_filter.py keeps them.

use std::collections::HashSet;
use std::sync::LazyLock;

use pyo3::prelude::*;

use crate::pyre::{Found, Halves, Lazy, Re, casefold, is_alpha, is_word, normal, one_line, strip};

// The longest text inside a bracket that is taken as a caption (a longer one is kept as words).
const TAG_CHARS: usize = 40;
// A word repeated this many times in a row, or more, is the model looping.
const LOOP_MIN: usize = 6;
const MARKS: &str = ".,;:!?。，、！？";
// CJK ideographs, kana and Hangul: one of them is a word on its own ("(笑)", laughter).
const CJK: &str = "⺀-鿿가-힯豈-﫿";

macro_rules! patterns {
    ($($name:ident = $pattern:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| made(&$pattern));)*
    };
}

// Returns: ``pattern`` with the most characters of a tag where it says <n>, and its marks where it says <marks>.
fn made(pattern: &str) -> Re {
    let most = format!("{{0,{TAG_CHARS}}}");
    let some = format!("{{1,{TAG_CHARS}}}");
    let pattern = pattern.replace("<n>", &most).replace("<n1>", &some);
    let pattern = pattern.replace("<cjk>", CJK);
    Re::new(&pattern.replace("<marks>", MARKS), "")
}

patterns! {
    // Whisper's timestamps as subtitles write them ("[00:00.000 --> 00:02.000]").
    TIMESTAMP = concat!(
        r"\[\s*\d{1,2}(?::\d{2}){1,2}[.,]\d{1,3}\s*-->\s*\d{1,2}(?::\d{2}){1,2}",
        r"[.,]\d{1,3}\s*\]"
    );
    // The model's special tokens: <|endoftext|>, <|nospeech|>, <|en|>, <|0.00|>.
    SPECIAL = r"<\|[^|<>\n]<n>\|>";
    // A group in ASCII brackets standing on its own (not straight after a letter, digit or _).
    ASCII_GROUP = r"(?<!\w)(?:\[([^\[\]\n]<n>)\]|\(([^()\n]<n>)\))";
    // A group in full-width or CJK brackets (CJK text has no spaces, so anywhere).
    CJK_GROUP = grouped(&["【】", "〔〕", "（）", "［］", "〖〗"]);
    // Japanese quotes: left out only when no letter or digit is inside ("「♪」").
    QUOTE = grouped(&["「」", "『』"]);
    // An action between asterisks standing on its own: *sighs*, *music* (not "2*3*4").
    ASTERISK = r"(?<!\w)\*(?=\S)[^*\n]<n1>(?<=\S)\*(?!\w)";
    // The same with spaces inside, as German subtitles mark music ("* Erinnersprache *"); left out unless words
    // stand on both sides of it ("x * y * z" is a sum).
    ASTERISK_SPACED = r"(?<!\S)\*\s+[^*\n]<n1>?\s+\*(?!\S)";
    // A bracket the model opened and never closed at the very end (it stopped mid-caption:
    // "( 字幕:郭文貴 字幕:郭文").
    UNCLOSED = r"(?<!\w)[\[(（【［]([^\[\]()（）【】［］\n]<n>)$";
    // Music notes, with the wave dash Japanese captions put after them.
    NOTES = r"[♩♪♫♬🎵🎶🎼]+[～〜~]*";
    // The TV captions' speaker change.
    SPEAKER = r">>+";
    // A dialogue dash at the start or after a sentence's end ("- Hello. - Hi.").
    DASH = r"(^|[.!?。！？])\s*[-–—]\s+";
    MARKS_APART = r"[<marks>](?:\s+[<marks>])+";
    MARK_AFTER_SPACE = r"\s+([<marks>])";
    BETWEEN_CJK = r"(?<=[<cjk>]) (?=[<cjk>])";
    SAME_MARKS = r"([,;:，、])\1+";
}

// Returns: The pattern of a group in any of ``pairs`` of brackets.
fn grouped(pairs: &[&str]) -> String {
    let each = pairs.iter().map(|pair| {
        let mut both = pair.chars();
        let (a, b) = (both.next().unwrap_or('('), both.next().unwrap_or(')'));
        format!(r"{a}([^{a}{b}\n]<n>){b}")
    });
    each.collect::<Vec<_>>().join("|")
}

fn is_alnum(c: char) -> bool {
    c != '_' && is_word(c)
}

fn inside<'t>(group: &Found<'t>) -> &'t str {
    (1..=5).find_map(|n| group.get(n)).unwrap_or_default()
}

// Returns: " " in place of a bracketed group that reads as a caption (at least two letters, a CJK character
//   counting as two, or no letter or digit at all), else the group as it was.
fn caption(group: &Found) -> String {
    let inner = inside(group);
    let is_cjk = |c| matches!(c, '\u{2e80}'..='\u{9fff}' | '\u{ac00}'..='\u{d7af}' | '\u{f900}'..='\u{faff}');
    let letters = inner.chars().filter(|c| is_alpha(*c));
    let letters: usize = letters.map(|c| if is_cjk(c) { 2 } else { 1 }).sum();
    if letters >= 2 || !inner.chars().any(is_alnum) {
        return " ".into();
    }
    group.text(0).into()
}

// Returns: ``text`` after something was left out, tidied: spaces collapsed (none left between two CJK characters),
//   a run of marks that only spaces separated kept as one (a full stop, question or exclamation mark before a
//   comma), no space before a mark, and no mark or space left at the start, nor a comma, colon or semicolon at the
//   end.
fn tidied(text: &str) -> String {
    let text = MARKS_APART.put(&one_line(text), |m| {
        let run: Vec<char> = m.text(0).chars().filter(|c| MARKS.contains(*c)).collect();
        let ends = run.iter().find(|c| ".!?。！？".contains(**c));
        ends.or(run.first())
            .copied()
            .map_or(String::new(), String::from)
    });
    let text = MARK_AFTER_SPACE.put(&text, |m| m.text(1).into());
    let text = BETWEEN_CJK.swap(&text, "");
    let text = SAME_MARKS.put(&text, |m| m.text(1).into());
    let text = text.trim_start_matches(|c| c == ' ' || MARKS.contains(c));
    text.trim_end_matches(|c| ",;:，、 ".contains(c)).into()
}

// Returns: ``text`` with every sound that isn't a word left out (see the header), tidied; "" when no letter or digit
//   is left. Text with nothing to leave out comes back as it was.
fn sounds_removed(text: &str) -> String {
    let out = TIMESTAMP.swap(text, " ");
    let out = SPECIAL.swap(&out, " ");
    let out = ASCII_GROUP.put(&out, caption);
    let out = CJK_GROUP.put(&out, caption);
    let out = QUOTE.put(&out, |m| {
        let has_words = inside(m).chars().any(is_alnum);
        if has_words { m.text(0) } else { " " }.into()
    });
    let out = UNCLOSED.put(&out, caption);
    let out = ASTERISK.swap(&out, " ");
    let out = ASTERISK_SPACED.put(&out, |m| {
        // (A word right before and right after it: arithmetic, and kept.)
        let (start, end) = m.span();
        let before = strip(&out[..start]).chars().next_back();
        let after = strip(&out[end..]).chars().next();
        let between = before.is_some_and(is_alnum) && after.is_some_and(is_alnum);
        if between { m.text(0) } else { " " }.into()
    });
    let out = NOTES.swap(&out, " ");
    let out = SPEAKER.swap(&out, " ");
    let out = DASH.put(&out, |m| format!("{} ", m.text(1)));
    let out = if out == text {
        strip(&out).into()
    } else {
        tidied(&out)
    };
    if out.chars().any(is_alnum) {
        out
    } else {
        String::new()
    }
}

// ------------------------------------------------------------------ lines made up in silence

// Whisper's stock lines on silence and noise, compared by their letters and digits only (case, marks, spaces and
// full-width forms do not count). A transcript that is one of these, or a run of them ("Thank you. Thank you.",
// "Thanks for watching! Bye."), on a quiet clip, is left out.
const STOCK_LINES: &[&str] = &[
    // English
    "Thank you.",
    "Thank you very much.",
    "Thank you so much.",
    "Thanks.",
    "Thanks for watching!",
    "Thank you for watching.",
    "Thank you so much for watching!",
    "Thanks for watching, bye!",
    "Thank you for listening.",
    "Please subscribe.",
    "Please subscribe to my channel.",
    "Subscribe to my channel.",
    "Like and subscribe.",
    "Don't forget to like and subscribe.",
    "Please like and subscribe.",
    "See you in the next video.",
    "I'll see you in the next video.",
    "See you next time.",
    "I'll see you next time.",
    "Bye.",
    "Bye-bye.",
    "Goodbye.",
    "you",
    "The end.",
    "Transcribed by https://otter.ai",
    "Transcription by CastingWords",
    "www.mooji.org",
    "A new video was uploaded on the channel.",
    // Japanese
    "ご視聴ありがとうございました",
    "ご清聴ありがとうございました",
    "ありがとうございました",
    "チャンネル登録をお願いします",
    "チャンネル登録よろしくお願いします",
    "おやすみなさい",
    // Chinese
    "谢谢观看",
    "謝謝觀看",
    "感谢观看",
    "感謝觀看",
    "谢谢大家",
    "謝謝大家",
    "谢谢",
    "謝謝",
    "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目",
    "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目",
    "优优独播剧场——YoYo Television Series Exclusive",
    "優優獨播劇場——YoYo Television Series Exclusive",
    // Korean
    "시청해주셔서 감사합니다",
    "시청해 주셔서 감사합니다",
    "구독과 좋아요 부탁드립니다",
    "감사합니다",
    "끝",
    // Russian
    "Продолжение следует...",
    "Спасибо за просмотр!",
    "Спасибо за внимание!",
    "Спасибо.",
    // German
    "Vielen Dank fürs Zuschauen!",
    "Danke fürs Zuschauen!",
    "Vielen Dank.",
    "Bis zum nächsten Mal.",
    "Tschüss!",
    "und",
    // French
    "Merci d'avoir regardé cette vidéo !",
    "Merci de votre attention.",
    "Merci.",
    // Spanish
    "¡Gracias por ver!",
    "Gracias por ver el video.",
    "Gracias.",
    "Muchas gracias.",
    "¡Suscríbete!",
    "y",
    // Italian
    "Grazie per la visione!",
    "Grazie a tutti.",
    "Grazie.",
    // Portuguese
    "Obrigado por assistir!",
    "Obrigado.",
    // Dutch
    "Bedankt voor het kijken!",
    // Polish
    "Dziękuję za uwagę.",
    "Dziękuję.",
];

patterns! {
    // Subtitle credits, over the same letters-and-digits form: on a quiet clip a whole transcript that is one is
    // left out ("Subtitles by the Amara.org community", "字幕由Amara.org社区提供", "Untertitel der
    // Amara.org-Community", "Субтитры сделал DimaTorzok", "Sous-titrage ST' 501", "MBC 뉴스 이덕영입니다").
    CREDITS = concat!(
        r".{0,40}amaraorg.{0,40}|",
        r"(?:subtitles|subtitled|captions|captioned|captioning|transcription|transcribed|translated|",
        r"translation)by.{1,40}|",
        r"(?:редактор)?субтитр.{0,60}|",
        r".{0,10}字幕.{0,30}|",
        r"untertitel.{0,50}|",
        r"soustitr.{0,50}|",
        r"subt[ií]tul.{0,50}|",
        r"sottotitol.{0,50}|",
        r"legendas?(?:pela|por).{0,40}|",
        r"napisy.{0,50}|",
        r"ondertitel.{0,50}|",
        r"mbc뉴스.{0,20}|",
        // French YouTube endings ("Je vous invite à vous abonner", and Whisper base's "Je vous invite à vous en
        // faire une autre vidéo." on a quiet clip, seen here).
        r"jevousinviteàvous.{0,60}"
    );
}

// Returns: The letters and digits of ``text``, case-folded, full-width forms made plain.
fn letters(text: &str) -> String {
    let text = casefold(&normal("NFKC", text));
    text.chars().filter(|c| is_alnum(*c)).collect()
}

static STOCK: LazyLock<HashSet<String>> = LazyLock::new(|| {
    let each = STOCK_LINES.iter().map(|x| letters(x));
    each.filter(|x| !x.is_empty()).collect()
});

// Returns: Whether ``text`` is wholly a stock line made up in silence, or a run of them, or a credit.
fn is_stock(text: &str) -> bool {
    let text = letters(text);
    if text.is_empty() {
        return false;
    }
    if CREDITS.whole(&text).is_some() {
        return true;
    }
    // (How far whole stock lines, one or more in any order, reach.)
    let longest = STOCK.iter().map(String::len).max().unwrap_or_default();
    let mut reached = vec![true];
    reached.resize(text.len() + 1, false);
    for end in 1..=text.len() {
        let from = (end.saturating_sub(longest)..end).filter(|from| reached[*from]);
        let mut lines = from.filter_map(|from| text.get(from..end));
        reached[end] = lines.any(|line| STOCK.contains(line));
    }
    reached[text.len()]
}

// Returns: ``word`` with a run of LOOP_MIN or more of the same piece between hyphens made one ("A-b-b-b-b-b-b-b-"
//   gives "A-b-").
fn hyphen_loop(word: &str) -> String {
    let parts: Vec<&str> = word.split('-').collect();
    if parts.len() < LOOP_MIN {
        return word.into();
    }
    let kept = runs(&parts, |p| casefold(p)).into_iter().flat_map(|run| {
        let most = if run.len() >= LOOP_MIN { 1 } else { run.len() };
        run[..most].iter().copied()
    });
    kept.collect::<Vec<_>>().join("-")
}

// Returns: ``all`` cut into its runs of the same one after the other, by ``key`` ("" is the same as none).
fn runs<'a, 't>(all: &'a [&'t str], key: impl Fn(&str) -> String) -> Vec<&'a [&'t str]> {
    let keys: Vec<String> = all.iter().map(|x| key(x)).collect();
    let (mut out, mut start) = (vec![], 0);
    for end in 1..=all.len() {
        if end == all.len() || keys[start].is_empty() || keys[end] != keys[start] {
            out.push(&all[start..end]);
            start = end;
        }
    }
    out
}

// Returns: ``text`` with each run of LOOP_MIN or more of the same word in a row (by its letters and digits) made one:
//   the run's first word, with the marks after its last ("No, no, no, no, no, no." gives "No.").
fn loops_collapsed(text: &str) -> String {
    let words: Vec<&str> = crate::py::words(text).collect();
    let hyphens = |w: &&str| w.matches('-').count() >= LOOP_MIN - 1;
    if words.len() < LOOP_MIN && !words.iter().any(hyphens) {
        return text.into();
    }
    let core = |word: &'_ str| {
        word.trim_end_matches(|c| c == '…' || MARKS.contains(c))
            .len()
    };
    let mut out: Vec<String> = vec![];
    for run in runs(&words, letters) {
        if run.len() >= LOOP_MIN {
            let (first, last) = (run[0], run[run.len() - 1]);
            out.push(format!("{}{}", &first[..core(first)], &last[core(last)..]));
        } else {
            out.extend(run.iter().map(|w| hyphen_loop(w)));
        }
    }
    let joined = out.join(" ");
    if joined == words.join(" ") {
        return text.into();
    }
    joined
}

// What harness/voice/speech_filter.py calls.
#[pymodule(name = "speech_filter")]
pub mod part {
    use super::*;

    // Returns: What ``of`` makes of ``text``.
    fn through<'py>(
        text: &Bound<'py, PyAny>,
        of: fn(&str) -> String,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([text])?;
        halves.back(text.py(), &of(&read))
    }

    #[pyfunction]
    fn sounds_removed<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        through(text, super::sounds_removed)
    }

    #[pyfunction]
    fn loops_collapsed<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        through(text, super::loops_collapsed)
    }

    #[pyfunction]
    fn stock_line(text: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(is_stock(&Halves::of([text])?.1[0]))
    }

    #[pymodule_init]
    fn init(part: &Bound<'_, PyModule>) -> PyResult<()> {
        part.add("TAG_CHARS", TAG_CHARS)?;
        part.add(
            "STOCK_LINES",
            pyo3::types::PyTuple::new(part.py(), STOCK_LINES)?,
        )
    }
}
