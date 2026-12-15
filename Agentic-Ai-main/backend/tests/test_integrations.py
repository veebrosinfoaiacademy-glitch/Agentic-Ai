"""Optional integrations. Offline: no Ollama, Neo4j or model is contacted."""

import json
import urllib.request

import httpx
import pytest

from app.config import settings
from app.services.groq_service import groq_service
from app.services.neo4j_graph import neo4j_graph, traversal_statement
from app.services.ollama_client import OllamaClient
from app.utils.errors import AppError
from tests.test_knowledge import ask, client, loaded  # noqa: F401  (fixtures)


@pytest.fixture
def ollama(monkeypatch):
    """Route the Ollama adapter to a handler instead of a server."""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    seen = {}

    def install(handler):
        adapter = OllamaClient()

        def record(request):
            seen["body"] = json.loads(request.content)
            return handler(request)

        adapter._http = httpx.Client(base_url="http://ollama.test", transport=httpx.MockTransport(record))
        groq_service._client = adapter
        return seen

    return install


def reply(message):
    return lambda request: httpx.Response(200, json={"model": "local", "choices": [{"message": message}]})


def test_ollama_needs_no_groq_key(monkeypatch, ollama):
    monkeypatch.setattr(settings, "GROQ_API_KEY", None)
    seen = ollama(reply({"content": " Hello "}))
    assert groq_service.is_configured
    assert groq_service.generate("Hi", json_mode=True).content == "Hello"
    assert seen["body"]["model"] == settings.OLLAMA_MODEL
    assert seen["body"]["response_format"] == {"type": "json_object"}


def test_ollama_tool_calls_are_read(ollama):
    call = {"id": "c1", "function": {"name": "search_records", "arguments": '{"query":"x"}'}}
    ollama(reply({"content": "", "tool_calls": [call]}))
    result = groq_service.chat(messages=[], tools=[{}])
    assert result.tool_calls == [{"id": "c1", "name": "search_records", "arguments": '{"query":"x"}'}]


@pytest.mark.parametrize("status, code", [(404, "AI_MODEL_UNAVAILABLE"), (500, "AI_PROVIDER_ERROR")])
def test_ollama_failures_map_to_app_errors(ollama, status, code):
    ollama(lambda request: httpx.Response(status))
    with pytest.raises(AppError) as error:
        groq_service.generate("Hi")
    assert error.value.code == code


def test_traversal_hop_limit_is_always_a_number():
    assert "*0..2]" in traversal_statement(2)
    with pytest.raises(ValueError):
        traversal_statement("2]-() DETACH DELETE (n")


def test_neo4j_failure_is_shown_and_not_replaced_by_memory(loaded, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "GRAPH_BACKEND", "neo4j")
    monkeypatch.setattr(settings, "NEO4J_PASSWORD", None)
    monkeypatch.setattr(neo4j_graph, "_driver", None)
    data = ask(loaded, mode="csl")
    assert data["graph"] is None
    assert data["trace"][0]["status"] == "error"
    assert "NEO4J_PASSWORD" in data["trace"][0]["error"]


def test_crew_mode_without_a_model_is_refused(loaded):  # noqa: F811
    response = loaded.post("/api/knowledge/ask", json={"question": "x", "mode": "crew"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AI_NOT_CONFIGURED"


def test_ontology_is_exported_as_rdf(loaded):  # noqa: F811
    data = loaded.get("/api/knowledge/ontology/rdf").json()["data"]
    assert (data["classes"], data["object_properties"]) == (3, 2)
    assert "a owl:Class" in data["turtle"]


def test_rdf_parsing_never_fetches_a_remote_context(monkeypatch):
    from app.services.rdf_service import to_rdf

    def refuse(*args, **kwargs):
        raise AssertionError("the network was used")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    hostile = {
        "@context": {
            "owl": "http://www.w3.org/2002/07/owl#",
            "ex": "urn:x:",
            "@import": "http://attacker.invalid/a",
            "t": {"@id": "ex:t", "@context": "http://attacker.invalid/b"},
        },
        "@graph": [{"@id": "ex:A", "@type": "owl:Class", "@context": "http://attacker.invalid/c"}],
    }
    assert to_rdf(json.dumps(hostile))["classes"] == 1
