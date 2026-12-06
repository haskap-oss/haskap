# harness/decide/criterion_kind.py
# Purpose: Classifies an acceptance criterion's text by fixed words as behaviour, a protected input kept unchanged, or a process aspect.
# Used by: harness.decide.criteria_plan, harness.ui.evidence_view (classify).
# The classification is recorded with the criterion (completeness: kind, aspects,
# evidence_path). protected: it names a path the task protects and says it stays unchanged;
# Haskap enforces that itself, so its evidence is Haskap's record (content hashes at the
# base and on the candidate, and the gate's protected_files rule:
# execution_evidence.protected_row), never a repository test. scope: it says only named
# files change; the recorded diff shows it. process: it names a closed aspect (delegation,
# review, replication, checkpoint, dependencies), shown only by the run's execution records;
# an aspect without a record rule (checkpoint) leaves the criterion without an evidence path
# (Haskap's gap, never the builder's). behaviour: everything else, shown by tests and
# measured checks. The words are few and explicit, so a loose word does not make a behaviour
# criterion a process one; the matched phrase is recorded so the classification can be
# disputed. The criteria are the person's or the planner's words, so in the person's language:
# the same few words are read in English and in each language of Settings, Language with
# translated pages (Chinese, Spanish, Hindi, Portuguese, French, Japanese, Korean, German;
# _OTHER, _UNCHANGED_OTHER, _EACH_OTHER, _SCOPE_OTHER), as whole words (Chinese, Japanese and
# Korean anywhere: harness.runtime.text_words.phrases). This applies only to criteria whose
# task states no evidence (harness.decide.criteria_plan): the planner states it for each
# criterion. Deterministic.

from __future__ import annotations

import re
from collections.abc import Iterable

from harness.runtime.text_words import phrases, plain

PROCESS_RULE = (
    "A criterion is about how the work was done when it names one of: delegation (delegate, "
    "delegated, delegation, a nested lead), review (independent review, independently "
    "reviewed, reviewed by, code review, peer review), replication (replicate, replicated, "
    "replication), no new or third-party dependencies, or a checkpoint. It is shown only by "
    "the run's records (delegation records; the dependency changes and the dependency check; "
    "replication measurements; "
    "the reviews recorded for the candidate, or for each milestone's candidate when it says "
    "each), never by a repository test. A criterion that names a protected input and says it "
    "stays unchanged is shown by Haskap's protected-input check: the file's content hash at "
    "the task base and on the candidate, and the final checks' protected_files rule.")

ASPECTS: dict[str, re.Pattern] = {
    "delegation": re.compile(r"\bdelegat(?:e|ed|es|ing|ion|ions)\b|\bnested\s+lead", re.IGNORECASE),
    "review": re.compile(r"\bindependent(?:ly)?\s+review\w*|\bindependently\s+reviewed\b|"
                         r"\breviewed\s+(?:by|independently)\b|\b(?:code|peer)\s+review\w*", re.IGNORECASE),
    "replication": re.compile(r"\breplicat(?:e|ed|es|ing|ion|ions)\b", re.IGNORECASE),
    "checkpoint": re.compile(r"\bcheckpoint(?:s|ed|ing)?\b", re.IGNORECASE),
    # "no third-party dependencies", "introduces no new dependencies": the
    # dependency records show it (a criterion's own words, never a guess at
    # what a test of it would do).
    "dependencies": re.compile(r"\b(?:no|without|zero)\s+(?:new\s+|added\s+|third[- ]party\s+|"
                               r"external\s+)*(?:dependenc(?:y|ies)|packages)\b", re.IGNORECASE),
}
# Aspects Haskap has a record rule for (harness.decide.execution_evidence).
# A task that states its evidence (harness.decide.criteria_plan) is not read by
# these words at all; they classify only criteria with no stated evidence.
RULED = frozenset({"delegation", "review", "replication", "dependencies"})
# "for each milestone / every increment": the review is asked of each one.
# Also "the milestones proceed in order, each verified and reviewed".
EACH = re.compile(r"\b(?:each|every)\b[^.;]{0,60}?\b(?:milestones?|increments?|steps?|stages?)\b|"
                  r"\b(?:milestones|increments|steps|stages)\b[^.;]{0,60}?\b(?:each|every\s+one)\b",
                  re.IGNORECASE)
UNCHANGED = re.compile(
    r"\b(?:un(?:changed|modified|altered|touched|edited)|intact|"
    r"(?:is|are|be|was|were|being|gets?|got)?\s*not\s+(?:be\s+)?(?:changed|modified|altered|"
    r"touched|edited|rewritten)|"
    r"(?:must|may|should|will|does|do)\s+not\s+(?:be\s+)?(?:change|modify|alter|touch|edit)\w*|"
    r"never\s+(?:changes?|changed|modified|touched|edited)|"
    r"(?:remains?|stays?|kept|left|is\s+kept)\s+(?:as\s+(?:it\s+)?is|the\s+same|unchanged|"
    r"identical|byte[- ]identical))", re.IGNORECASE)

# The same aspects in the other languages Haskap's page is translated into (read on
# text_words.plain(text)): few words, each naming the aspect plainly. Replication leaves out
# what also means reproducing a bug (Japanese 再現, Chinese 复现).
_NO_DEPS_OTHER = re.compile(
    r"\b(?:keine|ohne)\s+(?:(?:neuen?|zusätzlichen?|weiteren?|externen?)\s+)*"
    r"(?:Abhängigkeit\w*|Pakete?\b|Bibliothek\w*|Drittanbieter\w*)|"
    r"\b(?:aucune?|sans|pas\s+de)\s+(?:(?:nouvelles?|nouveaux?|autres?|externes?)\s+)*"
    r"(?:dépendances?|paquets?|bibliothèques?)\b|"
    r"\b(?:ninguna|ningún|sin|no\s+(?:se\s+)?(?:añade|añaden|agrega|agregan|introduce|introducen))"
    r"\s+(?:(?:nuevas?|nuevos?|externas?|externos?)\s+)*(?:dependencias?|paquetes?|bibliotecas?|"
    r"librerías?)\b|"
    r"\b(?:nenhuma|nenhum|sem|não\s+(?:adiciona|adicionam|introduz|introduzem|acrescenta))\s+"
    r"(?:(?:novas?|novos?|externas?|externos?)\s+)*(?:dependências?|pacotes?|bibliotecas?)\b|"
    r"(?:依存関係|依存パッケージ|依存ライブラリ|依存)\s*(?:を|は|が)?\s*(?:追加しない|追加せず|増やさない|"
    r"導入しない|入れない|なし|無し|ない)|"
    r"(?:의존성|종속성|라이브러리|패키지)\s*(?:을|를|은|는|이|가)?\s*(?:추가하지\s*않|도입하지\s*않|없이|"
    r"없음|없다|추가\s*없)|"
    r"(?:不|不得|不要|无需|无须)(?:引入|添加|增加|新增)(?:任何)?(?:新的?|额外的?|第三方的?|外部的?)*"
    r"(?:依赖|软件包|包|库)|(?:无|没有)(?:任何)?(?:新的?|额外的?|第三方的?|外部的?)*依赖|零依赖|"
    r"कोई\s+(?:(?:नई|नए|अतिरिक्त|बाहरी)\s+)?(?:निर्भरता\S*|डिपेंडेंसी\S*|पैकेज|लाइब्रेरी)\s+(?:नहीं|न)|"
    r"बिना\s+(?:(?:नई|नए|अतिरिक्त|बाहरी)\s+)?(?:निर्भरता\S*|डिपेंडेंसी\S*|पैकेज|लाइब्रेरी)",
    re.IGNORECASE)
# "No new dependencies" in a criterion or a constraint (harness.loop.detectors.constraint_lost),
#   in any of those languages; English is the ASPECTS pattern's.
NO_DEPENDENCIES_OTHER = _NO_DEPS_OTHER
_OTHER: dict[str, re.Pattern] = {
    "delegation": re.compile(
        r"\b(?:delegier\w*|delegation\w*|délégu\w*|délégation\w*|delega(?:r|n|d[oa]s?|ción|ção)?)"
        r"\b|委任|委譲|위임|委派|प्रत्यायोजन|प्रत्यायोजित", re.IGNORECASE),
    "review": phrases((
        "unabhängige Prüfung", "unabhängigen Prüfung", "unabhängige Überprüfung",
        "unabhängigen Überprüfung", "unabhängiges Review", "unabhängigen Review",
        "unabhängig geprüft", "unabhängig überprüft", "Code-Review", "Codeprüfung", "Peer-Review",
        "revue indépendante", "relecture indépendante", "examen indépendant", "revue de code",
        "relecture de code", "revue par les pairs", "revu indépendamment", "relu indépendamment",
        "revisión independiente", "revisado independientemente", "revisada independientemente",
        "revisión de código", "revisión por pares", "revisão independente",
        "revisado de forma independente", "revisão de código", "revisão por pares",
        "独立したレビュー", "独立レビュー", "コードレビュー", "ピアレビュー", "第三者レビュー",
        "독립적인 검토", "독립 검토", "독립적인 리뷰", "독립 리뷰", "코드 리뷰", "코드 검토", "동료 검토",
        "独立审查", "独立评审", "独立审核", "代码审查", "代码评审", "同行评审",
        "स्वतंत्र समीक्षा", "कोड समीक्षा", "कोड रिव्यू", "सहकर्मी समीक्षा")),
    "replication": re.compile(
        r"\b(?:repliziert\w*|replizier\w*|replikation\w*|réplication\w*|répliqu\w*|replicación|"
        r"replicad[oa]s?|replicar|replicação|replicável)\b|追試|复现实验|重复实验|재현\s*실험|प्रतिकृति",
        re.IGNORECASE),
    "checkpoint": phrases((
        "Prüfpunkt", "Prüfpunkte", "Prüfpunkten", "point de contrôle", "points de contrôle",
        "punto de control", "puntos de control", "ponto de controle", "pontos de controle",
        "ponto de verificação", "チェックポイント", "체크포인트", "检查点", "चेकपॉइंट")),
    "dependencies": _NO_DEPS_OTHER,
}
_UNCHANGED_OTHER = (
    phrases((
        "unverändert", "unangetastet", "bleibt gleich", "bleiben gleich", "bleibt wie es ist",
        "inchangé", "inchangée", "inchangés", "inchangées", "intact", "intacte", "intacts",
        "intactes", "tel quel", "telle quelle", "tels quels", "telles quelles",
        "sin cambios", "sin modificar", "sin modificaciones", "sin alterar", "intacto", "intacta",
        "intactos", "intactas", "tal cual", "tal como está", "inalterado", "inalterada",
        "inalterados", "inalteradas", "sem alterações", "sem alteração", "sem modificações",
        "como está", "変更しない", "変更されない", "変更されず", "変更なし", "変更せず",
        "変更してはならない", "変更してはいけない", "変えない", "そのまま", "手を加えない", "編集しない",
        "書き換えない", "改変しない", "변경하지 않", "변경되지 않", "변경하지 말", "수정하지 않",
        "수정되지 않", "수정하지 말", "바꾸지 않", "그대로 유지", "그대로 둔", "변경 없이", "손대지 않",
        "不变", "不修改", "不得修改", "不能修改", "不要修改", "不应修改", "不被修改", "不改动",
        "未修改", "未改动", "不更改", "不得更改", "原样", "अपरिवर्तित", "नहीं बदला", "नहीं बदली",
        "नहीं बदले", "नहीं बदलना", "नहीं बदलेगा", "नहीं बदलेगी", "बदला नहीं", "बदली नहीं", "बदले नहीं",
        "जस का तस", "जैसा है वैसा", "कोई बदलाव नहीं", "कोई परिवर्तन नहीं", "संशोधित नहीं")),
    re.compile(
        r"\b(?:wird|werden|darf|dürfen|soll|sollen)\s+nicht\s+(?:\w+\s+)?(?:geändert|verändert|"
        r"bearbeitet|angefasst|überschrieben)\b|\bnie(?:mals)?\s+(?:geändert|verändert|bearbeitet)\b|"
        r"\bn(?:e\s+|')(?:est|sont|doit|doivent|sera|seront)\s+(?:pas|jamais)\s+(?:être\s+)?"
        r"(?:modifi|chang|altér|touch|réécri)\w*|"
        r"\bno\s+(?:se\s+)?(?:(?:debe|deben|puede|pueden)\s+)?(?:ser\s+)?(?:modific|cambi|alter|"
        r"toc|edit)\w*|\bnunca\s+(?:se\s+)?(?:modific|cambi|alter)\w*|"
        r"\b(?:permanece|permanecen|queda|quedan|se\s+mantiene|se\s+mantienen)\s+(?:igual(?:es)?|"
        r"sin\s+cambios|intact\w*)|"
        r"\bnão\s+(?:(?:deve|devem|pode|podem|é|são|será|serão)\s+)?(?:ser\s+)?(?:alter|modific|"
        r"mudad|editad|tocad)\w*|\bnunca\s+(?:é\s+|são\s+)?(?:alterad|modificad)\w*|"
        r"\b(?:permanece|permanecem|fica|ficam|continua|continuam)\s+(?:igual|iguais|inalterad\w*|"
        r"intact\w*)", re.IGNORECASE))
_EACH_OTHER = (
    re.compile(r"\b(?:jede[nmrs]?|alle)\s+(?:einzelnen?\s+)?(?:Meilenstein\w*|Schritt\w*|Etappe\w*|"
               r"Inkrement\w*|Stufe\w*)|\bchaque\s+(?:jalon|étape|incrément|palier)|"
               r"\bcada\s+(?:hito|etapa|paso|incremento|fase|marco|passo)\b", re.IGNORECASE),
    phrases(("各マイルストーン", "マイルストーンごと", "マイルストーン毎", "各段階", "各ステップ",
             "ステップごと", "段階ごと", "각 마일스톤", "마일스톤마다", "각 단계", "단계마다", "每个里程碑",
             "每一个里程碑", "各里程碑", "每个阶段", "每一步", "每个步骤", "हर माइलस्टोन",
             "प्रत्येक माइलस्टोन", "हर चरण", "प्रत्येक चरण")))


# Returns: The protected paths (or files under a protected folder) the text names, as written.
def _named_paths(text: str, protected: Iterable[str]) -> list[str]:
    out = []
    for raw in protected or ():
        p = str(raw).strip().strip("/")
        if not p:
            continue
        hit = re.search(r"(?<![\w./-])" + re.escape(p) + r"(?:/[\w./-]+)?(?![\w-])", text)
        if hit:
            named = hit.group(0).rstrip(".")
            if named not in out:
                out.append(named)
    return out


# "Only README.md changes", "only README.md and docs/ are changed": the change
# may touch nothing else (``scope``, the recorded diff shows it).
SCOPE = re.compile(r"\bonly\s+(?P<what>[`'\"]?[\w./-]+[`'\"]?(?:\s*(?:,|\band\b)\s*[`'\"]?"
                   r"[\w./-]+[`'\"]?)*)\s+(?:changes?|is\s+changed|are\s+changed|is\s+modified|"
                   r"are\s+modified|may\s+change)\b", re.IGNORECASE)
_PATHISH = re.compile(r"[\w-]+(?:/[\w.-]*)*\.[A-Za-z0-9]+|[\w.-]+/(?:[\w.-]+/?)*")
# "Only X changes" in the other languages (read on text_words.plain(text)): the files as named
#   (``what``), joined by a comma or "and".
_FILE = r"[`'\"「]?[A-Za-z0-9_./-]+[`'\"」]?"
_FILES = (rf"(?P<what>{_FILE}(?:\s*(?:,|、|，|\bund\b|\bet\b|\by\b|\be\b|和|与|及|と|및|와|과|और)\s*"
          rf"{_FILE})*)")
_SCOPE_OTHER = tuple(re.compile(p, re.IGNORECASE) for p in (
    (rf"\bnur\s+(?:die\s+Dateien?\s+)?{_FILES}\s+(?:(?:wird|werden|darf|dürfen)\s+(?:\w+\s+)?"
     rf"(?:geändert|verändert|bearbeitet)|ändern?\s+sich)"),
    rf"\b(?:wird|werden)\s+nur\s+{_FILES}\s+(?:geändert|verändert|bearbeitet)",
    (rf"\bseul(?:e|s|es)?\s+(?:(?:le|la|les)\s+)?(?:fichiers?\s+)?{_FILES}\s+(?:(?:est|sont|peut|"
     rf"peuvent)\s+(?:être\s+)?modifié\w*|change(?:nt)?)"),
    rf"\bne\s+(?:modifie|change)(?:nt)?\s+que\s+{_FILES}",
    rf"\bs[oó]lo\s+(?:se\s+)?(?:cambia|cambian|modifica|modifican)\s+{_FILES}",
    rf"\bs[oó]lo\s+{_FILES}\s+(?:cambia|cambian|se\s+modifica|se\s+modifican)",
    (rf"\b(?:apenas|somente|só)\s+{_FILES}\s+(?:muda|mudam|é\s+alterad[oa]|são\s+alterad[oa]s|"
     rf"é\s+modificad[oa]|são\s+modificad[oa]s)"),
    (rf"\b(?:apenas|somente|só)\s+(?:se\s+)?(?:altera|alteram|modifica|modificam|muda|mudam)\s+"
     rf"{_FILES}"),
    rf"{_FILES}\s*(?:のみ|だけ)(?:を|が)?\s*(?:変更|修正|編集)",
    rf"{_FILES}\s*만\s*(?:을|를)?\s*(?:변경|수정)",
    rf"(?:只|仅|仅仅|只有|只能)\s*(?:修改|更改|改动|变更)\s*{_FILES}",
    rf"(?:只有|仅)\s*{_FILES}\s*(?:被)?(?:修改|更改|改动)",
    rf"(?:केवल|सिर्फ)\s+{_FILES}\s+(?:बदल|में\s+बदलाव)"))


# Returns: The first match of ``pattern`` in ``text``, else of any of ``others`` in the plain
#   text (text_words.plain).
def _first(pattern: re.Pattern | None, text: str, others=()) -> re.Match | None:
    m = pattern.search(text) if pattern is not None else None
    if m is None and others:
        said = plain(text)
        m = next((x for x in (o.search(said) for o in others) if x), None)
    return m


# Classifies one criterion's text.
# Inputs: protected are the task's protected paths.
# Returns: {"kind", "aspects", "paths", "scope_paths", "said", "each", "evidence_path"}: every
#   part it states is an aspect, all required; kind is behaviour (none), protected (that
#   alone) or process (any other); said is the matched phrases; each is set for a review asked
#   of every milestone; evidence_path is False when an aspect has no record rule or a scope
#   names no files.
def classify(text: str, protected: Iterable[str] = ()) -> dict:
    text = text or ""
    aspects: list[str] = []
    said: list[str] = []
    paths = _named_paths(text, protected)
    unchanged = _first(UNCHANGED, text, _UNCHANGED_OTHER)
    if paths and unchanged:
        aspects.append("protected")
        said.append(unchanged.group(0).strip())
    scope = _first(SCOPE, text, _SCOPE_OTHER)
    scope_paths = [m.group(0).strip("`'\"「」").rstrip("/") for m in
                   _PATHISH.finditer(scope.group("what"))] if scope else []
    if scope:
        aspects.append("scope")
        said.append(scope.group(0).strip())
    for a, rx in ASPECTS.items():
        m = _first(rx, text, (_OTHER[a],))
        if m:
            aspects.append(a)
            said.append(m.group(0))
    if not aspects:
        return {"kind": "behaviour", "aspects": [], "paths": [], "scope_paths": [], "said": "",
                "each": False, "evidence_path": True}
    ruled = set(aspects) - {"protected", "scope"} <= RULED and (not scope or bool(scope_paths))
    return {"kind": "protected" if aspects == ["protected"] else "process", "aspects": aspects,
            "paths": paths if "protected" in aspects else [], "scope_paths": scope_paths,
            "said": "; ".join(said), "each": bool(_first(EACH, text, _EACH_OTHER)) if "review" in aspects else False,
            "evidence_path": ruled}
