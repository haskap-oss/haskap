# harness/loop/schemas.py
# Purpose: Output schemas (pydantic) of the loop roles, each with the worker's proposed completion.
# Used by: harness.loop.engine, harness.loop.calls.
#
# The schema: of a loop state names one of SCHEMAS. Every worker schema carries
# completion: what the worker proposes is done, with its evidence references,
# uncertainties and unresolved items. Those are proposals; the work ledger
# (harness.loop.ledger) verifies them from records. Pydantic only. These classes
# have no docstrings on purpose: a docstring would become the schema description
# the model sees, and the Field descriptions are runtime text.

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from harness.agents.schemas import HelperOut


# A worker's proposed completion: the requirement ids it claims, its evidence references,
# uncertainties and unresolved items. Proposals only; Haskap verifies from its records.
class CompletionOut(BaseModel):
    claims_done: list[str] = Field(
        default_factory=list,
        description="Requirement ids you believe your work meets. Haskap verifies each "
                    "from its own records; saying so does not make it so.")
    evidence: list[str] = Field(
        default_factory=list,
        description="References that support those claims: rec: references, source ids, "
                    "measurement ids, test ids, files and lines.")
    uncertainties: list[str] = Field(default_factory=list,
                                     description="What you could not establish, and why.")
    unresolved: list[str] = Field(default_factory=list,
                                  description="What is left open, including inputs you lacked.")


# Base of every loop worker schema: adds the completion field.
class _Worker(BaseModel):
    completion: CompletionOut = Field(default_factory=CompletionOut)


# ------------------------------------------------------------- research

# One research question with why it matters and what would answer it.
class QuestionOut(BaseModel):
    id: str = Field(description="Q1, Q2, ...")
    question: str
    why: str = ""
    done_when: str = Field(default="", description="What would answer it.")


# The research questions a planning call proposes.
class QuestionsOut(_Worker):
    questions: list[QuestionOut] = Field(default_factory=list)


# One claim found for a question, with the source record id and the exact supporting quote.
class ClaimFoundOut(BaseModel):
    question_id: str
    claim: str
    source_id: str = Field(description="The id of the source record you read it in.")
    quote: str = Field(description="The exact words in the source that support it.")
    kind: Literal["source_finding", "interpretation"] = "source_finding"
    uncertainty: str = ""


# A research helper's answer (HelperOut) plus the claims it found and its completion.
class ResearchFindingsOut(HelperOut):
    claims: list[ClaimFoundOut] = Field(default_factory=list)
    completion: CompletionOut = Field(default_factory=CompletionOut)


# A support check's verdict on one claim.
class SupportVerdictOut(BaseModel):
    claim_id: str
    verdict: Literal["supports", "partial", "contradicts", "not_addressed"]
    reason: str = ""


# The support verdicts on the claims checked.
class SupportOut(_Worker):
    claims: list[SupportVerdictOut] = Field(default_factory=list)


# One report section and the verified claim or measurement ids it rests on.
class ReportSectionOut(BaseModel):
    title: str
    text: str
    claim_ids: list[str] = Field(default_factory=list,
                                 description="Verified claim or measurement ids this section rests on.")
    kind: Literal["finding", "interpretation", "uncertainty"] = "finding"


# The report's sections.
class ReportOut(_Worker):
    sections: list[ReportSectionOut] = Field(default_factory=list)


# ------------------------------------------------------------- science

# The metric comparison that would falsify a hypothesis.
class FalsifiedIfOut(BaseModel):
    metric: str
    op: Literal["<", "<=", ">", ">=", "==", "!="]
    value: float


# One preregistered hypothesis with its prediction and falsification rule.
class HypothesisOut(BaseModel):
    id: str
    statement: str
    prediction: str = Field(default="", description="What you expect to observe. A prediction "
                                                    "is not evidence: only the recorded runs "
                                                    "decide the hypothesis.")
    falsified_if: FalsifiedIfOut


# One research question the study answers, with the outputs that answer it.
class ResearchQuestionOut(BaseModel):
    id: str = Field(description="Q1, Q2, ...")
    question: str
    answered_by: list[str] = Field(
        default_factory=list,
        description="The output names (metric names the runs write to metrics.json) whose "
                    "recorded values answer it.")
    done_when: str = Field(default="", description="What result would answer it.")


# The primary metric and its direction.
class PrimaryMetricOut(BaseModel):
    name: str
    direction: Literal["min", "max"]
    definition: str = ""


# A dataset: a file in the repository, or data the experiment's code generates from the seed.
class DatasetOut(BaseModel):
    kind: Literal["file", "generated"] = Field(
        default="file", description="'file': data in the repository at `path`. 'generated': data "
                                    "the experiment's own code makes from the seed; name that code "
                                    "in `generator`.")
    path: str = Field(default="", description="kind file: the data file's path in the repository.")
    generator: str = Field(default="", description="kind generated: the code that makes the data, "
                                                   "as '<file>' or '<file>:<function>' in your "
                                                   "commit, e.g. 'research/experiment.py:make_input'.")
    source: str = ""
    license: str = ""


# One experimental condition: its id and the command that writes metrics.json to $HASKAP_OUT.
class ConditionOut(BaseModel):
    id: str
    argv: list[str] = Field(description="The command, as an argument list, run from the "
                                        "repository root. It writes metrics.json to $HASKAP_OUT.")


# The experiment protocol: conditions, seeds and how they are run, repeats and timeout.
class ProtocolOut(BaseModel):
    conditions: list[ConditionOut] = Field(default_factory=list)
    seeds: list[int] = Field(default_factory=list)
    seed_mode: Literal["per_run", "script"] = Field(
        default="per_run",
        description="'per_run': each run reads one seed from HASKAP_SEED (or '{seed}' in argv) and "
                    "Haskap runs every seed separately. 'script': the command takes the whole seed "
                    "set as '{seeds}' in its argv and runs them itself; Haskap runs it once per set.")
    repeats: int = 1
    timeout_s: int = 300


# The compute a preregistration asks for, checked against the local envelope.
class ComputeOut(BaseModel):
    cpu_s: int = 60
    mem_mb: int = 512
    gpu: bool = False
    gpu_mem_gb: int = 0
    data_not_local: list[str] = Field(default_factory=list,
                                      description="Datasets the protocol needs that are not in the repository.")


# A research stage a design may choose (harness.loop.science.STAGES).
StageName = Literal["question", "hypotheses", "background", "data", "methods", "implementation",
                    "experiments", "simulations", "outputs", "analysis", "comparison",
                    "uncertainty", "limitations", "reproducibility", "follow_up"]


# A study's design (its preregistration): questions, the stages it needs, hypotheses, data,
# methods, commands, outputs, analysis, comparison, uncertainty, dependencies and compute.
class PreregistrationOut(_Worker):
    research_questions: list[ResearchQuestionOut] = Field(
        default_factory=list, description="The research questions the study answers; at least "
                                          "one, unless it only tests hypotheses.")
    stages: list[StageName] = Field(
        default_factory=list,
        description="The stages this question needs, chosen from the list in your brief. Choose "
                    "only what the question needs: a comparison or hypotheses only when the "
                    "question asks for them.")
    hypotheses: list[HypothesisOut] = Field(
        default_factory=list, description="Only with the 'hypotheses' stage: each with a numeric "
                                          "falsification rule over an output.")
    primary_metric: PrimaryMetricOut | None = Field(
        default=None, description="The main output, when the study has one.")
    secondary: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list,
                               description="The methods, models or algorithms, one sentence each.")
    datasets: list[DatasetOut] = Field(default_factory=list)
    protocol: ProtocolOut
    outputs: list[str] = Field(
        default_factory=list,
        description="The output names the runs write to $HASKAP_OUT/metrics.json.")
    comparison: list[str] = Field(
        default_factory=list,
        description="Only with the 'comparison' stage: the ids of the conditions compared (two "
                    "or more).")
    uncertainty_plan: str = Field(
        default="", description="How uncertainty is estimated: seeds, repeats, spread, error "
                                "bounds.")
    analysis_plan: str = ""
    analysis_argv: list[str] = Field(default_factory=list,
                                     description="Only with the 'analysis' stage: the analysis "
                                                 "command; reads $HASKAP_RESULTS, writes "
                                                 "metrics.json.")
    exploratory: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(
        default_factory=list,
        description="Every module outside the Python standard library the code imports. Haskap "
                    "checks each in the measurement environment before anything runs.")
    assumptions: list[str] = Field(
        default_factory=list, description="Assumptions the study rests on and does not test.")
    compute: ComputeOut = Field(default_factory=ComputeOut)
    background_claim_ids: list[str] = Field(default_factory=list)


# One issue a critique raises, blocking or minor.
class CritiqueIssueOut(BaseModel):
    id: str
    severity: Literal["blocking", "minor"]
    detail: str


# A critique's verdict (accept or revise) and its issues.
class CritiqueOut(_Worker):
    verdict: Literal["accept", "revise"]
    issues: list[CritiqueIssueOut] = Field(default_factory=list)


# An interpretation's verdict on one hypothesis, with the measurements it rests on.
class HypothesisVerdictOut(BaseModel):
    id: str
    verdict: Literal["supported", "not_supported", "inconclusive"]
    measurement_ids: list[str] = Field(default_factory=list)
    reasoning: str = ""


# A number a statement gives, by output name, as the cited runs recorded it.
class StatedValueOut(BaseModel):
    name: str = Field(description="The output name, as in the runs' metrics.")
    value: float


# One interpreted claim, its kind, its measurement ids and the numbers it states.
class InterpretedClaimOut(BaseModel):
    text: str
    kind: Literal["observed", "analysis", "interpretation"] = Field(
        default="interpretation",
        description="'observed': what the runs recorded; 'analysis': what the analysis computed "
                    "from them; 'interpretation': what you conclude from them.")
    measurement_ids: list[str] = Field(default_factory=list)
    values: list[StatedValueOut] = Field(
        default_factory=list, description="Each number the claim states, as a cited run "
                                          "recorded it.")


# The answer to one research question, from the recorded runs.
class AnswerOut(BaseModel):
    question_id: str
    status: Literal["answered", "partly_answered", "not_answered"] = "answered"
    answer: str = Field(description="The answer as the runs show it; with not_answered, why the "
                                    "runs cannot answer it.")
    measurement_ids: list[str] = Field(default_factory=list)
    values: list[StatedValueOut] = Field(
        default_factory=list, description="Each number the answer states, as a cited run "
                                          "recorded it.")


# The interpretation of the measurements: answers, hypothesis verdicts, claims, failed runs,
# limitations, unverified assumptions and follow-up.
class InterpretationOut(_Worker):
    answers: list[AnswerOut] = Field(default_factory=list,
                                     description="One answer per research question.")
    hypotheses: list[HypothesisVerdictOut] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    claims: list[InterpretedClaimOut] = Field(default_factory=list)
    failed_runs: list[str] = Field(
        default_factory=list,
        description="Each run that failed, starting with its measurement id, with what its "
                    "failure means for the answers.")
    assumptions: list[str] = Field(
        default_factory=list, description="Assumptions the conclusions rest on that the runs "
                                          "did not test.")
    follow_up: list[str] = Field(default_factory=list,
                                 description="Questions or runs the results call for.")


# ------------------------------------------------------------- projects and refinement

# One milestone: its requirement ids, done-when text and dependencies.
class MilestoneOut(BaseModel):
    id: str = Field(description="M1, M2, ...")
    title: str
    requirement_ids: list[str] = Field(default_factory=list)
    done_when: str = ""
    depends_on: list[str] = Field(default_factory=list)


# The milestones a planning call proposes.
class MilestonesOut(_Worker):
    milestones: list[MilestoneOut] = Field(default_factory=list)


# A reference supporting a criterion score, with an optional quote.
class EvidenceRefOut(BaseModel):
    ref: str
    quote: str = ""


# The Evaluator's score (0 to 10) for one rubric criterion, with evidence and failing
# examples.
class CriterionScoreOut(BaseModel):
    id: str
    score: float = Field(description="0 to 10.")
    evidence: list[EvidenceRefOut] = Field(default_factory=list)
    failing_examples: list[str] = Field(default_factory=list)


# A passage the Evaluator flags as generic, with why.
class GenericFlagOut(BaseModel):
    text: str
    why: str = ""


# The Evaluator's rubric scores and generic flags.
class EvaluationOut(_Worker):
    criteria: list[CriterionScoreOut] = Field(default_factory=list)
    generic_flags: list[GenericFlagOut] = Field(default_factory=list)


# ------------------------------------------------------------- diagnose and repair

# One hypothesis about a symptom's cause and its status.
class HypothesisCauseOut(BaseModel):
    id: str = Field(description="H1, H2, ... (keep an id when you return to a hypothesis).")
    statement: str = Field(description="What may cause the symptom, in one sentence.")
    evidence: str = Field(default="", description="What you read or ran that bears on it: files and "
                                                  "lines, records, outputs.")
    status: Literal["open", "confirmed", "refuted"] = "open"
    test_by: str = Field(default="", description="How it could be confirmed or refuted.")


# A diagnosis: the symptom, the expected behaviour, files and records read, and hypotheses.
class DiagnosisOut(_Worker):
    symptom: str = Field(description="The symptom as observed or reported, in your words.")
    expected: str = Field(description="The behaviour expected instead.")
    relevant_files: list[str] = Field(default_factory=list,
                                      description="Repository paths of the code involved.")
    records: list[str] = Field(default_factory=list,
                               description="Records you read: logs, earlier outputs, issue text, "
                                           "tests; each with where it is.")
    hypotheses: list[HypothesisCauseOut] = Field(default_factory=list)


# A reproduction: the pytest node ids that must fail on the original version, and what
# they show.
class ReproductionOut(_Worker):
    tests: list[str] = Field(
        default_factory=list,
        description="The pytest node ids of the reproduction ('path/test_x.py::test_name'), each "
                    "in a test file of your commit. Haskap runs exactly these on a fresh copy of "
                    "the original version with your test files added; each must fail there.")
    symptom: str = Field(default="", description="The failure each test shows on the original "
                                                 "version, and how it matches the symptom.")
    expected: str = Field(default="", description="What each test expects instead.")
    hypotheses: list[HypothesisCauseOut] = Field(default_factory=list)


# A repair: the cause found, the change, and the regression tests that must fail on the
# original version and pass on the repair.
class RepairOut(_Worker):
    cause: str = Field(description="The cause you found, with where it is (file and lines).")
    hypotheses: list[HypothesisCauseOut] = Field(default_factory=list)
    change: str = Field(default="", description="What the repair changes and why it is enough.")
    regression_tests: list[str] = Field(
        default_factory=list,
        description="The pytest node ids of your regression check ('path/test_x.py::test_name'). "
                    "Haskap runs each on the original version, where it must fail, and on your "
                    "version, where it must pass. Empty: the recorded reproduction is the check.")


# ------------------------------------------------------------- agent steps

# One artifact a step says it made: its kind, and where it is (a file in the commit) or
# what it is (text or data in the answer).
class StepArtifactOut(BaseModel):
    kind: str = Field(description="The artifact kind id the step's outputs name (for example "
                                  "document, data, files, cad-model).")
    path: str = Field(default="", description="For files in your commit: the path, relative "
                                              "to the repository root. Empty otherwise.")
    text: str = Field(default="", description="For a document: its text.")
    data: str = Field(default="", description="For data: the JSON value, written as JSON "
                                              "text.")


# A question for the person, asked through the Task Planner, with options when there are
# any.
class NeedsInputOut(BaseModel):
    question: str
    options: list[str] = Field(default_factory=list)


# An agent step's answer: what it did, the artifacts it made, whether its work is
# finished, and a question when it cannot go on without the person.
class StepOut(_Worker):
    report: str = Field(description="What you did and found, in a few sentences.")
    artifacts: list[StepArtifactOut] = Field(
        default_factory=list,
        description="Each output the step asks for, once. Haskap checks every one: a file "
                    "must be in your commit in the right format; a document or data must be "
                    "given here.")
    done: bool = Field(default=True, description="False when the work needs another round "
                                                 "of this step.")
    needs_input: NeedsInputOut | None = Field(
        default=None, description="Only when you cannot go on without the person's answer: "
                                  "the question. The run then waits for the answer.")


# One finding of a review, with its severity and the evidence it rests on.
class StepFindingOut(BaseModel):
    severity: Literal["blocking", "minor"]
    claim: str
    evidence: list[str] = Field(default_factory=list,
                                description="Files and lines, measurements or records.")


# A review step's verdict on the work it reviews: accept, revise (with the changes asked)
# or cannot_verify (with why); a CAD review also names the criteria its look at the model
# shows met (criteria_met: Haskap counts them as reviewer-judged, harness.decide.completeness).
class StepReviewOut(_Worker):
    verdict: Literal["accept", "revise", "cannot_verify"] = Field(
        description="accept: the work meets its assignment; revise: it must change (say how "
                    "in change_requests); cannot_verify: you could not check it (say why in a "
                    "finding).")
    findings: list[StepFindingOut] = Field(default_factory=list)
    change_requests: list[str] = Field(default_factory=list)
    criteria_met: list[str] = Field(
        default_factory=list,
        description="The ids (AC1, AC2, ...) of the acceptance criteria your brief gives you to "
                    "judge that the model you looked at shows met. Name one only when you "
                    "checked it in the viewer, and say in a finding what showed it. Empty when "
                    "your brief gives you none.")


SCHEMAS: dict[str, type[BaseModel]] = {
    c.__name__: c for c in (
        QuestionsOut, ResearchFindingsOut, SupportOut, ReportOut, PreregistrationOut,
        CritiqueOut, InterpretationOut, MilestonesOut, EvaluationOut,
        DiagnosisOut, ReproductionOut, RepairOut, StepOut, StepReviewOut)
}
