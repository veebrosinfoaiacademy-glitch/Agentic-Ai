"""The knowledge feature: ontology, retrieval, agent and routes. Fully offline."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.dependencies.auth import require_user
from app.dependencies.quota import enforce_ai_quota
from app.main import app
from app.schemas.auth_schemas import UserData
from app.services import knowledge_service as store_module
from app.services.groq_service import GroqChatResult, GroqResult, groq_service
from app.services.knowledge_service import SAMPLE_DIRECTORY
from app.services.ontology_service import validate_ontology
from app.services.retrieval_service import chunk_text, vector_search
from app.utils.errors import AppError

QUESTION = "Which products did Asha Demo order?"


class MemoryCollection:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def _matching(self, query):
        return [r for r in self.rows if all(r.get(k) == v for k, v in query.items())]

    def find(self, query):
        return list(self._matching(query))

    def find_one(self, query):
        return next(iter(self._matching(query)), None)

    def replace_one(self, query, document, upsert=False):
        self.delete_one(query)
        self.rows.append(dict(document))

    def delete_one(self, query):
        for row in self._matching(query)[:1]:
            self.rows.remove(row)


def _user(identifier: str):
    return lambda: UserData(id=identifier, email="u@example.com", created_at=datetime.now(UTC))


@pytest.fixture
def client(monkeypatch, groq_unconfigured):
    sources, ontologies = MemoryCollection(), MemoryCollection()
    monkeypatch.setattr(store_module, "get_knowledge_collection", lambda: sources)
    monkeypatch.setattr(store_module, "get_ontologies_collection", lambda: ontologies)
    app.dependency_overrides[require_user] = _user("alice")
    app.dependency_overrides[enforce_ai_quota] = _user("alice")
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def loaded(client):
    assert client.post("/api/knowledge/samples").status_code == 200
    return client


def ask(client, question=QUESTION, mode="agent"):
    response = client.post("/api/knowledge/ask", json={"question": question, "mode": mode})
    assert response.status_code == 200, response.text
    return response.json()["data"]


# --- Ontology ---------------------------------------------------------------


@pytest.mark.parametrize(
    "content, expected",
    [
        ("{", "Not valid JSON"),
        ("[]", "top level"),
        ('{"@context": {}, "@graph": []}', "non-empty"),
        ('{"@context": {}, "@graph": [{"@type": "owl:Class"}]}', "no '@id'"),
        ('{"@context": {}, "@graph": [{"@id": "ex:A", "@type": "owl:Class"}]}', "does not declare"),
        (
            '{"@context": {"ex": "u:"}, "@graph": [{"@id": "ex:r", "@type": "owl:ObjectProperty"}]}',
            "rdfs:domain",
        ),
    ],
)
def test_invalid_ontologies_explain_the_problem(content, expected):
    validation = validate_ontology(content)
    assert not validation.valid
    assert any(expected in error for error in validation.errors), validation.errors


def test_sample_ontologies_are_valid():
    for name in ("active", "reference"):
        text = (SAMPLE_DIRECTORY / f"ontology_{name}.jsonld").read_text(encoding="utf-8")
        assert validate_ontology(text).errors == []


def test_invalid_ontology_is_not_saved(client):
    response = client.put("/api/knowledge/ontology", json={"content": "{"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "ONTOLOGY_INVALID"
    assert client.get("/api/knowledge/ontology").json()["data"]["active"] is None


def test_coverage_counts_against_the_reference(loaded):
    data = loaded.get("/api/knowledge/ontology").json()["data"]
    report = {m["metric"]: m for m in data["coverage"]}
    assert (report["entity_coverage"]["matched"], report["entity_coverage"]["expected"]) == (3, 4)
    assert report["relationship_coverage"]["missing"] == ["product suppliedby supplier"]
    assert report["attribute_coverage"]["value"] == pytest.approx(6 / 7, abs=0.001)
    assert data["graph"]["problems"] == []
    assert len(data["graph"]["nodes"]) == 10


# --- Ingestion and retrieval ------------------------------------------------


def test_lineage_is_stable_until_content_changes(loaded):
    before = loaded.get("/api/knowledge/sources").json()["data"]["sources"]
    assert len({s["run_id"] for s in before}) == 1
    again = loaded.post("/api/knowledge/samples").json()["data"]["sources"]
    assert {s["status"] for s in again} == {"unchanged"}
    assert [s["run_id"] for s in again] == [s["run_id"] for s in before]

    changed = loaded.post(
        "/api/knowledge/sources", files={"file": ("products.csv", b"product_id,name\nP-10,Lamp\n")}
    ).json()["data"]
    assert changed["status"] == "replaced"
    assert changed["run_id"] != before[0]["run_id"]


@pytest.mark.parametrize(
    "filename, content, status",
    [
        ("a.exe", b"x", 415),
        ("a.csv", b"", 422),
        ("a.csv", b"id,id\n1,2\n", 422),
        ("a.csv", b"id,name\n1\n", 422),
        ("a.json", b"{}", 422),
        ("a.json", b'[{"a": {"b": 1}}]', 422),
    ],
)
def test_bad_uploads_are_rejected(client, filename, content, status):
    response = client.post("/api/knowledge/sources", files={"file": (filename, content)})
    assert response.status_code == status, response.text


def test_chunks_respect_size_and_overlap():
    chunks = chunk_text("abcdefghij" * 30, size=100, overlap=20)
    assert all(len(c) <= 100 for c in chunks)
    assert chunks[0][-20:] == chunks[1][:20]


def test_character_ngrams_tolerate_a_typo():
    items = [{"id": "a", "text": "refunds are paid in seven days"}]
    assert vector_search(items, "refnd", "tfidf", 3, 0.05) == []
    assert vector_search(items, "refnd", "char_ngram", 3, 0.05)


# --- Modes ------------------------------------------------------------------


def test_rag_mode_never_shows_a_graph(loaded):
    data = ask(loaded, mode="rag")
    assert data["graph"] is None
    assert data["paths_run"] == ["rag_documents", "rag_records"]
    assert not any(e["kind"] == "entity" for e in data["evidence"])


def test_csl_mode_walks_relationships(loaded):
    data = ask(loaded, mode="csl")
    ids = {node["id"] for node in data["graph"]["nodes"]}
    assert {"Customer:C-001", "Order:O-1001", "Order:O-1002", "Product:P-10", "Product:P-30"} <= ids
    assert "Customer:C-002" not in ids
    assert "no Cypher" in data["graph"]["queries"][0]["type"]


def test_offline_agent_uses_both_and_says_so(loaded):
    data = ask(loaded)
    assert data["paths_run"] == ["csl_graph", "rag_documents"]
    assert [t["tool"] for t in data["trace"]] == ["query_knowledge_graph", "search_documents"]
    assert data["router"].startswith("keyword rules")
    assert data["generation"] == "extractive"


def test_no_evidence_is_reported(loaded):
    data = ask(loaded, "What is the airspeed of a swallow?")
    assert data["evidence"] == [] and data["generation"] == "none"


def test_missing_ontology_is_a_visible_tool_error(client):
    data = ask(client, mode="csl")
    assert data["trace"][0]["status"] == "error"
    assert data["paths_run"] == [] and data["graph"] is None


def test_another_user_sees_nothing(loaded):
    app.dependency_overrides[require_user] = _user("bob")
    app.dependency_overrides[enforce_ai_quota] = _user("bob")
    assert loaded.get("/api/knowledge/sources").json()["data"]["sources"] == []
    assert loaded.get("/api/knowledge/sources/customers").status_code == 404
    assert loaded.delete("/api/knowledge/sources/customers").status_code == 404
    assert ask(loaded)["evidence"] == []


def test_routes_require_a_token():
    anonymous = TestClient(app)
    assert anonymous.get("/api/knowledge/sources").status_code == 401
    assert anonymous.post("/api/knowledge/ask", json={"question": "x"}).status_code == 401


@pytest.mark.parametrize("body", [{"question": "  "}, {"question": "x" * 501}, {"question": "x", "mode": "z"}])
def test_invalid_questions_are_rejected(client, body):
    assert client.post("/api/knowledge/ask", json=body).status_code == 422


# --- With a (fake) language model -------------------------------------------


def _turn(*calls):
    return GroqChatResult(
        content="" if calls else "DONE",
        model="fake",
        tool_calls=[{"id": f"c{i}", "name": n, "arguments": a} for i, (n, a) in enumerate(calls)],
    )


def _fake_model(monkeypatch, turns, answer):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_fake_test_key_do_not_use")
    seen = []
    replies = iter(turns)

    def chat(**kwargs):
        seen.append(kwargs)
        return next(replies)

    monkeypatch.setattr(groq_service, "chat", chat)
    monkeypatch.setattr(groq_service, "generate", lambda **_: GroqResult(content=answer, model="fake"))
    return seen


def test_model_chosen_tools_run_and_bad_citations_are_removed(loaded, monkeypatch):
    seen = _fake_model(
        monkeypatch,
        [_turn(("query_knowledge_graph", json.dumps({"query": QUESTION}))), _turn()],
        "Trail Lamp and Water Filter [G1] [S99].",
    )
    data = ask(loaded)
    assert [t["tool"] for t in data["trace"]] == ["query_knowledge_graph"]
    assert "rag_records" not in data["paths_run"]
    assert "[S99]" not in data["answer"] and "[G1]" in data["answer"]
    assert any("S99" in w for w in data["warnings"])
    assert seen[1]["messages"][-1]["role"] == "tool"


def test_bad_tool_calls_are_contained(loaded, monkeypatch):
    _fake_model(
        monkeypatch,
        [_turn(("drop_database", "{}"), ("search_documents", "not json"), ("search_records", "{}")), _turn()],
        "unused",
    )
    data = ask(loaded)
    assert [t["status"] for t in data["trace"]] == ["error"] * 3
    assert data["generation"] == "none" and data["paths_run"] == []


def test_tool_loop_is_bounded(loaded, monkeypatch):
    call = ("search_documents", '{"query": "refunds"}')
    seen = _fake_model(monkeypatch, [_turn(call)] * 20, "Refunds [S1].")
    data = ask(loaded)
    assert len(seen) == settings.AGENT_MAX_STEPS
    assert len(data["trace"]) == settings.AGENT_MAX_STEPS


def test_provider_errors_reach_the_client(loaded, monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_fake_test_key_do_not_use")

    def fail(**_):
        raise AppError("AI_PROVIDER_TIMEOUT", "AI service timed out. Please try again.", 504)

    monkeypatch.setattr(groq_service, "chat", fail)
    response = loaded.post("/api/knowledge/ask", json={"question": QUESTION})
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "AI_PROVIDER_TIMEOUT"


def test_chat_parses_tool_calls(groq_configured):
    call = SimpleNamespace(id="1", function=SimpleNamespace(name="search_documents", arguments="{}"))
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[call]))], model="m"
    )
    completions = SimpleNamespace(create=lambda **_: response)
    groq_service._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    result = groq_service.chat(messages=[], tools=[])
    assert result.tool_calls == [{"id": "1", "name": "search_documents", "arguments": "{}"}]


# --- Evaluation -------------------------------------------------------------


def evaluate(client, answer, method="auto"):
    return client.post(
        "/api/knowledge/evaluate",
        json={
            "question": "How long do refunds take?",
            "answer": answer,
            "evidence": ["Refunds take 7 working days."],
            "method": method,
        },
    )


def test_quoted_offline_answer_is_not_scored_as_invented(loaded):
    data = ask(loaded)
    assert "Water Filter" in data["answer"]
    report = loaded.post(
        "/api/knowledge/evaluate",
        json={
            "question": QUESTION,
            "answer": data["answer"],
            "evidence": [e["text"] for e in data["evidence"]],
        },
    ).json()["data"]
    assert {m["metric"]: m["score"] for m in report["metrics"]}["hallucination"] == 0


def test_heuristic_flags_an_invented_number(client):
    good = evaluate(client, "Refunds take 7 working days [S1].").json()["data"]
    bad = evaluate(client, "Refunds take 99 working days.").json()["data"]
    assert good["method"] == "heuristic"
    assert {m["metric"]: m["score"] for m in good["metrics"]}["hallucination"] == 0
    assert {m["metric"]: m["score"] for m in bad["metrics"]}["hallucination"] == 1


def test_llm_evaluation_without_a_key_is_refused(client):
    response = evaluate(client, "x", method="llm")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AI_NOT_CONFIGURED"


# --- Contextual precision and recall -----------------------------------------

EVAL_CASES = json.loads((SAMPLE_DIRECTORY / "eval_cases.json").read_text(encoding="utf-8"))["cases"]


def scores(client, **extra):
    body = {
        "question": "How long do refunds take?",
        "answer": "Refunds take 7 working days.",
        "evidence": ["Refunds take 7 working days.", "Standard delivery is quick."],
        "method": "heuristic",
        **extra,
    }
    data = client.post("/api/knowledge/evaluate", json=body).json()["data"]
    return data, {m["metric"]: m["score"] for m in data["metrics"]}


def test_context_metrics_need_a_reference_answer(client):
    data, found = scores(client)
    assert "contextual_recall" not in found
    assert data["not_measured"] == ["contextual_precision", "contextual_recall"]


def test_context_precision_rewards_relevant_items_ranked_first(client):
    expected = "Refunds take 7 working days."
    _, first = scores(client, expected_answer=expected)
    _, last = scores(client, expected_answer=expected, evidence=["Standard delivery is quick.", expected])
    assert (first["contextual_precision"], first["contextual_recall"]) == (1.0, 1.0)
    assert (last["contextual_precision"], last["contextual_recall"]) == (0.5, 1.0)


def test_context_recall_is_zero_when_the_fact_was_not_retrieved(client):
    _, found = scores(client, expected_answer="Refunds take 99 working days.")
    assert found["contextual_recall"] == 0


def test_model_judge_scores_context_from_its_relevant_items(client, monkeypatch, groq_configured):
    reply = {
        "faithfulness": 1,
        "relevancy": 1,
        "hallucination": 0,
        "relevant_items": [2, 9],
        "contextual_recall": 0.5,
    }
    seen = {}

    def fake_generate(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(content=json.dumps(reply), model="judge")

    monkeypatch.setattr(groq_service, "generate", fake_generate)
    _, found = scores(client, method="llm", expected_answer="Refunds take 7 working days.")
    assert (found["contextual_precision"], found["contextual_recall"]) == (0.5, 0.5)
    assert "Reference answer" in seen["user_prompt"]


@pytest.mark.parametrize("case", EVAL_CASES, ids=lambda case: case["id"])
def test_sample_retrieval_regression(loaded, case):
    """The SAMPLE questions must keep retrieving what their answers need."""
    data = ask(loaded, case["question"], case["mode"])
    _, found = scores(
        loaded,
        question=case["question"],
        answer=data["answer"],
        evidence=[e["text"] for e in data["evidence"]],
        expected_answer=case["expected_answer"],
    )
    assert found["contextual_recall"] == 1.0
