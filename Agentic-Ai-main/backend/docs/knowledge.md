# Knowledge Agent: RAG, CSL and agent

A local, demonstrable slice. It is not production-ready and is not the Calibo
Semantic Layer product: "CSL" here means an ontology-backed semantic layer
built to the same ideas.

## Run it

Needs Python, Node and a MongoDB (local is fine). From the project root:

```bash
# backend
cd backend
python -m venv .venv
.venv/Scripts/activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example .env         # set MONGODB_URI and JWT_SECRET
uvicorn app.main:app --port 8000

# frontend, second terminal
cd frontend
npm install
cp .env.example .env
npm run dev
```

Local MongoDB: `MONGODB_URI=mongodb://localhost:27017`.

Then: open http://localhost:5173, create an account, open **Knowledge Agent**,
click **Load sample data**, and ask a question.

## How the three parts connect

```
question -> Knowledge Agent -> search_documents       (RAG)  -\
                            -> search_records         (RAG)   +-> evidence -> cited answer -> evaluation
                            -> query_knowledge_graph  (CSL)  -/
```

| Mode | Closest named pattern | Who chooses the tools |
|---|---|---|
| `agent` | Hybrid RAG (vector and graph) | The model (Groq tool calling); keyword rules when no key is set |
| `rag` | Plain RAG | Fixed: documents and records. No graph, no query details |
| `csl` | Graph RAG | Fixed: graph, plus passages naming the entities asked about |
| `crew` | Hybrid RAG | A CrewAI agent (needs `CREW_ENABLED=true` and a model) |

The response lists the tools that ran (`trace`), the retrieval paths that ran
(`paths_run`) and the evidence. `graph` is `null` unless the graph was queried.

## With and without a language model

| | `GROQ_API_KEY` set | Not set |
|---|---|---|
| Routing | Model picks tools | Keyword rules |
| Answer | Written by the model, citations checked | Evidence quoted |
| Evaluation | Model judge | Word-overlap heuristic |
| Retrieval, graph, coverage, lineage | Same | Same |

Set the key in `backend/.env` and restart. A provider failure returns an error;
it never silently falls back to offline mode.

Each question and each evaluation counts against the per-user AI quota, even
offline. One question may make up to `AGENT_MAX_STEPS` + 1 provider calls.

## Sample data

`backend/sample_data/` is fictional: three customer, four order and three
product rows, two policy documents, and two ontologies. The reference ontology
deliberately asks for more (a Supplier class) so coverage is partial.

Try:

- *Which products did Asha Demo order?* (graph and documents)
- *How long do refunds take?* (documents)
- *What happens to order O-1002 if it is delayed?*

## Ingestion and lineage

Upload `.txt .md .pdf .docx` (documents) or `.csv .json` (records). The source
ID is the file name without its extension; uploading that name again replaces
it. Each source stores a SHA-256 content hash, an ingestion run ID and the time.
Identical content and chunk settings are reported `unchanged` and keep their
run ID. Loading the samples is one run.

## Chunking and "embeddings"

| Setting | Trade-off |
|---|---|
| `RAG_CHUNK_SIZE` | Small: sharper matches, less context. Large: the reverse |
| `RAG_CHUNK_OVERLAP` | Protects sentences on a boundary, at the cost of repetition |
| `RAG_EMBEDDER=tfidf` | Whole words; precise, misses variations |
| `RAG_EMBEDDER=char_ngram` | Character trigrams; tolerates typos, noisier |
| `RAG_TOP_K`, `RAG_MIN_SCORE` | More results against more noise |

Changing a chunk setting takes effect when the source is uploaded again.

Both embedders are sparse TF-IDF computed locally. **Neither understands
meaning**, so synonyms and paraphrases are missed. Vectors are computed per
query, which suits small data only. Markdown headings start a new chunk; there
is no table-aware chunking, so a large table in a document can be split from
its header row. Records are indexed one row at a time with column names.

## Ontology format

A subset of JSON-LD: `@context` plus a flat `@graph`. It is checked
structurally; it is not full JSON-LD processing or OWL reasoning.

| `@type` | Needs | Optional mapping |
|---|---|---|
| `owl:Class` | `@id` | `csl:source`, `csl:keyColumn` (required with source), `csl:labelColumn` |
| `owl:DatatypeProperty` | `rdfs:domain` | `csl:column` |
| `owl:ObjectProperty` | `rdfs:domain`, `rdfs:range` | `csl:column` (foreign key in the domain's source) |

`csl:` terms are defined by this project only. See
`sample_data/ontology_active.jsonld`.

**Coverage** = reference items also in the active ontology / reference items,
matched by label, ignoring case. Entity coverage counts classes; relationship
coverage counts (domain, name, range); attribute coverage counts (class, name).
It measures agreement with the reference, not whether either one is correct.

**Graph queries** match entity names or keys in the question (otherwise class
names), then follow relationships up to `GRAPH_MAX_HOPS`. With the default
`GRAPH_BACKEND=memory` no Cypher or graph database is involved. It does not aggregate, count or filter. Documents are
linked to entities by name matching, not entity extraction.

## Evaluation

Faithfulness (claims supported by evidence), relevancy (answers the question)
and hallucination (invented claims), each 0 to 1, with thresholds from
`EVAL_*`.

Contextual precision (are the useful items ranked first) and contextual recall
(was everything the answer needs retrieved) are scored only when you supply an
`expected_answer`; otherwise the response lists them under `not_measured`.
Evidence is read in retrieval order. Their 0.50 pass marks are placeholders.

`sample_data/eval_cases.json` holds SAMPLE questions with expected answers.
`pytest tests/test_knowledge.py` fails if retrieval stops finding what they need.

The first three thresholds are also example values. The training material quotes 0.90 / 0.85 /
0.10, and separately a 0.50 relevancy mark for RAG; someone needs to decide.

The heuristic is only a smoke test. A quoted offline answer scores as faithful
by construction, and a false sentence made of words from the evidence passes.
The model judge and DeepEval both use the same model that wrote the answer.

## API

All under `/api/knowledge`, all require a bearer token: `GET /config`,
`POST /samples`, `GET|POST /sources`, `GET|DELETE /sources/{id}`,
`GET|PUT /ontology`, `GET /ontology/rdf`, `POST /ask`, `POST /evaluate`. Schemas are at `/docs`.

## Why LangChain

The project had no orchestration framework. CrewAI has no usable release for
Python 3.14, which this was built on. `langchain-core` supplies the tool
definitions and argument validation; the bounded loop is in
`app/agents/knowledge_agent.py`, and model calls still go through
`groq_service.py`.

## Optional integrations

All are off by default. Install with
`pip install -r requirements-optional.txt` (Python 3.10-3.13 because of CrewAI).

| Feature | Switch on | Needs |
|---|---|---|
| Local model | `LLM_PROVIDER=ollama` | Ollama and `ollama pull qwen3:1.7b` |
| Cypher graph retrieval | `GRAPH_BACKEND=neo4j`, `NEO4J_PASSWORD` | Neo4j 5 and Java |
| DeepEval scoring | button, or `"method": "deepeval"` | a model |
| CrewAI routing | `CREW_ENABLED=true` | a model |
| RDF / Turtle view | always on | `rdflib` (in `requirements.txt`) |

`LLM_PROVIDER=ollama` also serves the Content and Developer agents.

### Local start on Windows

`scripts/start-local.ps1` starts Ollama, Neo4j and the backend. It expects
portable copies under `%USERPROFILE%\agentic-tools`: `ollama\`, `jre\`, `neo4j\`,
`models\`, a `venv313\` with the optional requirements, and
`neo4j-password.txt`. Deleting that folder removes all of them.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
```

Stop the Ollama and Neo4j windows when you are done; they keep using memory.

### Neo4j

MongoDB stays the source of truth. Each graph query rebuilds that user's graph
in Neo4j, then traverses it with Cypher; nodes and statements carry the owner.
Linking the question to entities is still name matching in Python. A Neo4j
failure shows as a tool error; there is no silent fallback to memory.

### What was observed with qwen3:1.7b on a CPU

One laptop, sample data, not a benchmark:

- Answers took roughly 20 to 60 seconds; DeepEval about 3 minutes.
- In `agent` mode it searched rows, not the graph, for *Which products did Asha
  Demo order?* and so could not answer. `csl` mode answered it correctly.
- As a DeepEval judge it gave a correct refund answer 0.5 for hallucination.
  Do not rely on a model this small for scoring.

### Not integrated

Databricks, Unity Catalog, Snowflake, Cortex, S3, OpenAI, Gemini, Anthropic,
AWS and Azure: no accounts or credentials were available to build or check them.
`deploy/k8s`, `backend/Dockerfile` and `.gitlab-ci.yml` are untested.

## Errors

| Code | Meaning |
|---|---|
| `KNOWLEDGE_SOURCE_INVALID`, `DOCUMENT_*` | Bad or unsupported file |
| `KNOWLEDGE_SOURCE_NOT_FOUND` | Missing, or belongs to another user |
| `ONTOLOGY_INVALID` | `details` lists each problem |
| `AI_*` | Missing credentials or provider failure |
| `GRAPH_BACKEND_ERROR` | Neo4j unreachable or not configured (seen in `trace`) |
| `OPTIONAL_NOT_INSTALLED` | An optional package is missing |
| Tool error in `trace` | That tool failed; others still run |

Access control is per user only. There are no document-level permissions or
shared sources.
