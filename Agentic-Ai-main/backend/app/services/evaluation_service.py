"""Answer and retrieval checks for one answer.

Faithfulness, relevancy and hallucination are always scored. Contextual precision
and recall need a reference answer, so they are scored only when one is supplied.

Three methods, always labelled in the result:

* "llm"       - the configured model judges the answer against the evidence.
* "deepeval"  - DeepEval's metrics, judged by the configured model. Optional.
* "heuristic" - word overlap, no model. A smoke test, not a quality judgement:
                it cannot detect a wrong statement built from the right words.

The thresholds come from settings and are example values, not requirements.
"""

import re

from pydantic import BaseModel, Field

from app.config import settings
from app.prompts.knowledge_prompts import (
    JUDGE_PROMPT,
    REFERENCE_JUDGE_PROMPT,
    build_judge_prompt,
)
from app.services import deepeval_service
from app.services.groq_service import groq_service
from app.services.retrieval_service import tokenize
from app.utils.ai_output import parse_structured

_CITATION = re.compile(r"\[[SG]\d+\]")
_SUPPORTED = 0.7
# Share of a reference sentence one item must contain to count as relevant.
_RELEVANT = 0.5


class Judgement(BaseModel):
    faithfulness: float = Field(ge=0, le=1)
    relevancy: float = Field(ge=0, le=1)
    hallucination: float = Field(ge=0, le=1)
    unsupported_claims: list[str] = Field(default_factory=list)
    explanation: str = ""


class ReferenceJudgement(Judgement):
    """What the model also returns when a reference answer is supplied."""

    relevant_items: list[int]
    contextual_recall: float = Field(ge=0, le=1)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", _CITATION.sub("", text))
    return [s for s in parts if tokenize(s)]


def _share(sentence: str, known: set[str]) -> float:
    """Share of a sentence's words found in `known`; 0 if a number is missing."""
    tokens = tokenize(sentence)
    if any(t not in known and any(c.isdigit() for c in t) for t in tokens):
        return 0.0
    return sum(t in known for t in tokens) / len(tokens)


def _context_precision(relevant: list[bool]) -> float:
    """Rank-weighted: relevant items placed early score higher than late ones."""
    hits, total = 0, 0.0
    for rank, is_relevant in enumerate(relevant, start=1):
        if is_relevant:
            hits += 1
            total += hits / rank
    return total / hits if hits else 0.0


def _heuristic_context(expected: str, evidence: list[str]) -> tuple[float, float]:
    """(precision, recall) of the evidence against a reference answer."""
    wanted = _sentences(expected)
    if not wanted:
        return 0.0, 0.0
    items = [set(tokenize(item)) for item in evidence]
    everything = set().union(*items)
    recall = sum(_share(s, everything) >= _SUPPORTED for s in wanted) / len(wanted)
    relevant = [any(_share(s, item) >= _RELEVANT for s in wanted) for item in items]
    return _context_precision(relevant), recall


def _heuristic(question: str, answer: str, evidence: list[str]) -> Judgement:
    known = set(tokenize(" ".join(evidence)))
    plain = _CITATION.sub("", answer)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", plain) if tokenize(s)]

    support, unsupported = [], []
    for sentence in sentences:
        tokens = tokenize(sentence)
        share = sum(t in known for t in tokens) / len(tokens)
        support.append(share)
        # A number or identifier absent from the evidence fails the sentence
        # however many other words match.
        invented = any(t not in known and any(c.isdigit() for c in t) for t in tokens)
        if share < _SUPPORTED or invented:
            unsupported.append(sentence.strip())

    asked = set(tokenize(question))
    answered = set(tokenize(plain))
    return Judgement(
        faithfulness=sum(support) / len(support) if support else 0.0,
        relevancy=len(asked & answered) / len(asked) if asked else 0.0,
        hallucination=len(unsupported) / len(sentences) if sentences else 0.0,
        unsupported_claims=unsupported,
        explanation="Word-overlap heuristic; no language model was used.",
    )


def evaluate(
    question: str,
    answer: str,
    evidence: list[str],
    method: str,
    expected_answer: str | None = None,
) -> dict:
    """Score an answer. method is "auto", "heuristic", "llm" or "deepeval".

    Evidence is taken to be in retrieval order, which contextual precision uses.
    """
    if method == "auto":
        method = "llm" if groq_service.is_configured else "heuristic"

    model, context = None, {}
    if method == "deepeval":
        scores, explanation = deepeval_service.score(question, answer, evidence, expected_answer)
        model = groq_service.model
        context = {k: v for k, v in scores.items() if k.startswith("contextual")}
        judgement = Judgement(
            **{k: v for k, v in scores.items() if k not in context}, explanation=explanation
        )
    elif method == "llm":
        result = groq_service.generate(
            user_prompt=build_judge_prompt(question, answer, evidence, expected_answer),
            system_prompt=REFERENCE_JUDGE_PROMPT if expected_answer else JUDGE_PROMPT,
            temperature=0.0,
            max_tokens=1500,
            json_mode=True,
        )
        schema = ReferenceJudgement if expected_answer else Judgement
        judgement = parse_structured(schema, result.content, "answer_evaluation")
        model = result.model
        if expected_answer:
            chosen = set(judgement.relevant_items)
            relevant = [n in chosen for n in range(1, len(evidence) + 1)]
            context = {
                "contextual_precision": _context_precision(relevant),
                "contextual_recall": judgement.contextual_recall,
            }
    else:
        judgement = _heuristic(question, answer, evidence)
        if expected_answer:
            precision, recall = _heuristic_context(expected_answer, evidence)
            context = {"contextual_precision": precision, "contextual_recall": recall}

    limits = {
        "faithfulness": ("min", settings.EVAL_FAITHFULNESS_MIN),
        "relevancy": ("min", settings.EVAL_RELEVANCY_MIN),
        "hallucination": ("max", settings.EVAL_HALLUCINATION_MAX),
    }
    if context:
        limits["contextual_precision"] = ("min", settings.EVAL_CONTEXT_PRECISION_MIN)
        limits["contextual_recall"] = ("min", settings.EVAL_CONTEXT_RECALL_MIN)
    metrics = []
    for name, (direction, threshold) in limits.items():
        score = round(context[name] if name in context else getattr(judgement, name), 3)
        passed = score >= threshold if direction == "min" else score <= threshold
        metrics.append(
            {"metric": name, "score": score, "threshold": threshold, "direction": direction, "passed": passed}
        )

    return {
        "method": method,
        "model": model,
        "metrics": metrics,
        "not_measured": [] if context else ["contextual_precision", "contextual_recall"],
        "passed": all(m["passed"] for m in metrics),
        "unsupported_claims": judgement.unsupported_claims,
        "explanation": judgement.explanation,
        "threshold_note": "Thresholds are configurable example values, not agreed requirements.",
    }
