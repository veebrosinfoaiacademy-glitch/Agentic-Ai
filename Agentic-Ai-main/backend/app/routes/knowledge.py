"""Knowledge endpoints: sources, ontology, questions and evaluation."""

from typing import Literal

from fastapi import APIRouter, File, UploadFile

from app.agents.knowledge_agent import knowledge_agent
from app.config import settings
from app.dependencies.auth import CurrentUser
from app.dependencies.quota import QuotaCheckedUser
from app.schemas.common_schemas import SuccessResponse, success
from app.schemas.knowledge_schemas import AskRequest, EvaluateRequest, OntologyRequest
from app.services.evaluation_service import evaluate
from app.services.groq_service import groq_service
from app.services.knowledge_service import knowledge_service
from app.services.ontology_service import coverage, validate_ontology
from app.services.retrieval_service import build_graph
from app.utils.errors import AppError

router = APIRouter(tags=["Knowledge Agent"])


@router.get("/config", response_model=SuccessResponse, summary="Retrieval and model settings")
def get_config(user: CurrentUser) -> dict:
    return success(
        data={
            "llm_configured": groq_service.is_configured,
            "llm_provider": settings.LLM_PROVIDER,
            "graph_backend": settings.GRAPH_BACKEND,
            "crew_available": settings.CREW_ENABLED and groq_service.is_configured,
            "model": groq_service.model if groq_service.is_configured else None,
            "embedder": settings.RAG_EMBEDDER,
            "chunk_size": settings.RAG_CHUNK_SIZE,
            "chunk_overlap": settings.RAG_CHUNK_OVERLAP,
            "top_k": settings.RAG_TOP_K,
            "min_score": settings.RAG_MIN_SCORE,
        }
    )


@router.post("/samples", response_model=SuccessResponse, summary="Load the SAMPLE data set")
async def load_samples(user: CurrentUser) -> dict:
    loaded = await knowledge_service.load_samples(user.id)
    return success(data={"sources": loaded}, message="Sample data loaded")


@router.post("/sources", response_model=SuccessResponse, summary="Ingest a document or record file")
async def ingest_source(user: CurrentUser, file: UploadFile = File(...)) -> dict:
    return success(data=await knowledge_service.ingest(user.id, file), message="Source ingested")


@router.get("/sources", response_model=SuccessResponse, summary="List sources with lineage")
def list_sources(user: CurrentUser) -> dict:
    sources = [knowledge_service.summary(s) for s in knowledge_service.sources(user.id)]
    return success(data={"sources": sources})


@router.get("/sources/{source_id}", response_model=SuccessResponse, summary="Inspect chunks or rows")
def get_source(source_id: str, user: CurrentUser) -> dict:
    source = knowledge_service.source(user.id, source_id)
    content = source["chunks"] if source["kind"] == "document" else source["rows"]
    return success(data={**knowledge_service.summary(source), "content": content})


@router.delete("/sources/{source_id}", response_model=SuccessResponse, summary="Delete a source")
def delete_source(source_id: str, user: CurrentUser) -> dict:
    knowledge_service.delete(user.id, source_id)
    return success(data={}, message="Source deleted")


@router.put("/ontology", response_model=SuccessResponse, summary="Validate and save an ontology")
def put_ontology(request: OntologyRequest, user: CurrentUser) -> dict:
    warnings = knowledge_service.save_ontology(user.id, request.name, request.content)
    return success(data={"warnings": warnings}, message="Ontology saved")


@router.get("/ontology", response_model=SuccessResponse, summary="Ontology, coverage and graph")
def get_ontology(user: CurrentUser) -> dict:
    texts = {n: knowledge_service.ontology_text(user.id, n) for n in ("active", "reference")}
    parsed = {n: validate_ontology(t) if t else None for n, t in texts.items()}
    active = parsed["active"].ontology if parsed["active"] else None
    reference = parsed["reference"].ontology if parsed["reference"] else None

    report = None
    if active and reference:
        report = coverage(
            active,
            reference,
            {
                "entity": settings.ONTOLOGY_ENTITY_COVERAGE_MIN,
                "relationship": settings.ONTOLOGY_RELATIONSHIP_COVERAGE_MIN,
                "attribute": settings.ONTOLOGY_ATTRIBUTE_COVERAGE_MIN,
            },
        )
    graph = None
    if active:
        built = build_graph(active, knowledge_service.sources(user.id))
        graph = {**built, "nodes": list(built["nodes"].values())}

    return success(
        data={
            **texts,
            "warnings": parsed["active"].warnings if parsed["active"] else [],
            "coverage": report,
            "graph": graph,
        }
    )


@router.get("/ontology/rdf", response_model=SuccessResponse, summary="Ontology as RDF (Turtle)")
def get_ontology_rdf(user: CurrentUser, name: Literal["active", "reference"] = "active") -> dict:
    content = knowledge_service.ontology_text(user.id, name)
    if not content:
        raise AppError("KNOWLEDGE_SOURCE_NOT_FOUND", "No ontology is stored under that name.", 404)
    try:
        from app.services.rdf_service import to_rdf
    except ImportError:
        raise AppError("OPTIONAL_NOT_INSTALLED", "rdflib is not installed.", 503) from None
    return success(data=to_rdf(content))


@router.post("/ask", response_model=SuccessResponse, summary="Answer a question from the sources")
def ask(request: AskRequest, user: QuotaCheckedUser) -> dict:
    return success(data=knowledge_agent.ask(user.id, request.question, request.mode))


@router.post("/evaluate", response_model=SuccessResponse, summary="Score an answer against evidence")
def evaluate_answer(request: EvaluateRequest, user: QuotaCheckedUser) -> dict:
    return success(
        data=evaluate(
            request.question,
            request.answer,
            request.evidence,
            request.method,
            request.expected_answer,
        )
    )
