"""DeepEval scoring, judged by whichever model the app is configured to use.

Optional: needs `deepeval` (requirements-optional.txt). Its telemetry and
automatic .env loading are switched off before it is imported.
"""

import logging
import os

from app.services.groq_service import groq_service
from app.utils.ai_output import parse_structured
from app.utils.errors import AppError

logger = logging.getLogger("app.deepeval")


def _load():
    os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    os.environ.setdefault("DEEPEVAL_DISABLE_DOTENV", "1")
    try:
        from deepeval import metrics, test_case
        from deepeval.models import DeepEvalBaseLLM
    except ImportError:
        raise AppError(
            "OPTIONAL_NOT_INSTALLED", "DeepEval is not installed (requirements-optional.txt).", 503
        ) from None
    return metrics, test_case.LLMTestCase, DeepEvalBaseLLM


def _judge(base_class):
    class AppModel(base_class):
        def load_model(self):
            return self

        def generate(self, prompt: str, schema=None):
            reply = groq_service.generate(
                user_prompt=prompt, temperature=0.0, max_tokens=2000, json_mode=True
            )
            return parse_structured(schema, reply.content, "deepeval") if schema else reply.content

        async def a_generate(self, prompt: str, schema=None):
            return self.generate(prompt, schema)

        def get_model_name(self) -> str:
            return groq_service.model

    return AppModel()


def score(question: str, answer: str, evidence: list[str], expected_answer: str | None) -> tuple[dict, str]:
    """Return ({metric: score}, explanation)."""
    if not groq_service.is_configured:
        raise AppError("AI_NOT_CONFIGURED", "AI service is not configured", 503)
    if not evidence:
        raise AppError("VALIDATION_ERROR", "DeepEval needs at least one evidence item.", 422)
    metrics, LLMTestCase, base = _load()
    model = _judge(base)
    case = LLMTestCase(
        input=question,
        actual_output=answer,
        expected_output=expected_answer,
        retrieval_context=evidence,
        context=evidence,
    )
    wanted = {
        "faithfulness": metrics.FaithfulnessMetric,
        "relevancy": metrics.AnswerRelevancyMetric,
        "hallucination": metrics.HallucinationMetric,
    }
    if expected_answer:
        wanted["contextual_precision"] = metrics.ContextualPrecisionMetric
        wanted["contextual_recall"] = metrics.ContextualRecallMetric

    scores, reasons = {}, []
    for name, metric_class in wanted.items():
        metric = metric_class(model=model, async_mode=False, include_reason=True)
        try:
            metric.measure(case, _show_indicator=False)
            scores[name] = min(1.0, max(0.0, float(metric.score)))
        except AppError:
            raise
        except Exception as exc:
            logger.error("DeepEval %s failed (%s)", name, type(exc).__name__)
            raise AppError(
                "AI_INVALID_OUTPUT",
                f"DeepEval could not score {name}. Small local models often return malformed output.",
                502,
            ) from exc
        reasons.append(f"{name}: {metric.reason}")
    return scores, " ".join(reasons)
