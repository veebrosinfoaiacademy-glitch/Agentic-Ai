"""Request models for the knowledge endpoints."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.services.ontology_service import MAX_ONTOLOGY_CHARACTERS

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question
    mode: Literal["agent", "rag", "csl", "crew"] = "agent"


class OntologyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Literal["active", "reference"] = "active"
    content: str = Field(min_length=1, max_length=MAX_ONTOLOGY_CHARACTERS)


class EvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question
    answer: str = Field(min_length=1, max_length=8000)
    evidence: list[Annotated[str, Field(max_length=10_000)]] = Field(max_length=60)
    method: Literal["auto", "heuristic", "llm", "deepeval"] = "auto"
    # A reference answer written by a person. Needed for contextual precision and recall.
    expected_answer: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None
    ) = None
