"""CrewAI as an alternative way to choose tools (mode "crew").

The crew only gathers evidence, through the same bounded tools and trace as the
other modes. The cited answer is then written and checked by KnowledgeAgent, so
CrewAI's own final text is discarded.

Optional: needs `crewai` (requirements-optional.txt, Python 3.10-3.13).
"""

import logging
import os

from pydantic import BaseModel

from app.config import settings
from app.prompts.knowledge_prompts import ROUTER_PROMPT
from app.utils.errors import AppError

logger = logging.getLogger("app.agents.crew")


def _load():
    # Telemetry and tracing off before the first import.
    os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    try:
        from crewai import LLM, Agent
        from crewai.tools import BaseTool
    except ImportError:
        raise AppError(
            "OPTIONAL_NOT_INSTALLED", "CrewAI is not installed (requirements-optional.txt).", 503
        ) from None
    return Agent, LLM, BaseTool


def _llm(llm_class):
    if settings.LLM_PROVIDER == "ollama":
        return llm_class(
            model=f"ollama/{settings.OLLAMA_MODEL}",
            base_url=f"{settings.OLLAMA_BASE_URL.rstrip('/')}/v1",
            temperature=0.0,
            timeout=settings.OLLAMA_TIMEOUT_SECONDS,
            reasoning_effort=settings.OLLAMA_REASONING_EFFORT or None,
        )
    return llm_class(
        model=f"groq/{settings.GROQ_MODEL}",
        api_key=settings.GROQ_API_KEY,
        temperature=0.0,
        timeout=settings.GROQ_TIMEOUT_SECONDS,
    )


def route(run, question: str, max_calls: int) -> None:
    """Let a single CrewAI agent call the run's tools."""
    Agent, LLM, BaseTool = _load()
    from app.agents.knowledge_agent import ToolInput

    calls = {"made": 0}

    class RunTool(BaseTool):
        name: str
        description: str
        args_schema: type[BaseModel] = ToolInput

        def _run(self, query: str) -> str:
            if calls["made"] >= max_calls:
                return "Tool limit reached. Reply DONE."
            calls["made"] += 1
            return run.call(self.name, {"query": query})

    tools = [RunTool(name=t.name, description=t.description) for t in run.tools.values()]
    try:
        agent = Agent(
            role="Evidence gatherer",
            goal="Call the tools needed to find evidence for the question.",
            backstory=ROUTER_PROMPT,
            tools=tools,
            llm=_llm(LLM),
            max_iter=settings.AGENT_MAX_STEPS,
            verbose=False,
            allow_delegation=False,
        )
        agent.kickoff(question)
    except AppError:
        raise
    except Exception as exc:
        logger.error("CrewAI run failed (%s): %s", type(exc).__name__, str(exc)[:300])
        raise AppError("AI_PROVIDER_ERROR", "The CrewAI agent could not reach or use the model.", 502) from exc
