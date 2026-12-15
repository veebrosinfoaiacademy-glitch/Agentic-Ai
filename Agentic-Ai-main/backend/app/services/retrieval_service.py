"""Chunking, local vector search and the in-memory knowledge graph.

Pure functions over plain dicts: no database, HTTP or model calls.

"Embeddings" here are sparse TF-IDF vectors computed locally. They match words
(or character trigrams), not meaning, so synonyms and paraphrases are missed.
That keeps the demo free and offline; docs/knowledge.md explains the trade-off.
"""

import math
import re
from collections import Counter, deque

from app.services.ontology_service import Ontology

EMBEDDERS = ("tfidf", "char_ngram")

_TOKEN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
_STOPWORDS = frozenset(
    "a an and any are as at be been by can did do does for from had has have how i if in is it its "
    "me my of on or our please show tell than that the their them there these they this to was we "
    "were what when where which who whom why will with would you your".split()
)


def tokenize(text: str) -> list[str]:
    """Lower-cased content words. Identifiers such as O-1001 stay whole."""
    tokens = []
    for token in _TOKEN.findall(text.lower()):
        if token in _STOPWORDS:
            continue
        # Deliberately crude plural folding, so "orders" finds "order".
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


def _features(text: str, embedder: str) -> list[str]:
    tokens = tokenize(text)
    if embedder == "tfidf":
        return tokens
    padded = (f" {token} " for token in tokens)
    return [word[i : i + 3] for word in padded for i in range(len(word) - 2)]


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    """Pack paragraphs into chunks of at most `size` characters.

    A Markdown heading starts a new chunk, so a passage stays with its section
    title. A paragraph longer than `size` is cut into overlapping windows.
    """
    step = max(size - overlap, 1)
    chunks: list[str] = []
    current = ""
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block:
            continue
        if current and (block.startswith("#") or len(current) + len(block) + 2 > size):
            chunks.append(current)
            current = ""
        if len(block) > size:
            for start in range(0, len(block), step):
                chunks.append(block[start : start + size])
                if start + size >= len(block):
                    break
            continue
        current = f"{current}\n\n{block}" if current else block
    if current:
        chunks.append(current)
    return chunks


def row_text(source_id: str, row: dict) -> str:
    """One record as text, keeping each value next to its column name."""
    return " | ".join([source_id, *(f"{k}: {v}" for k, v in row.items())])


def passages(sources: list[dict], kind: str) -> list[dict]:
    """Every searchable unit of one kind ("document" or "records"), with lineage."""
    items = []
    for source in sources:
        if source["kind"] != kind:
            continue
        units = (
            source["chunks"]
            if kind == "document"
            else [row_text(source["source_id"], row) for row in source["rows"]]
        )
        label = "chunk" if kind == "document" else "row"
        for number, text in enumerate(units, start=1):
            items.append(
                {
                    "kind": "passage" if kind == "document" else "record",
                    "id": f"{source['source_id']}#{label}-{number}",
                    "text": text,
                    "source_id": source["source_id"],
                    "content_hash": source["content_hash"],
                    "run_id": source["run_id"],
                }
            )
    return items


def vector_search(
    items: list[dict], query: str, embedder: str, top_k: int, min_score: float
) -> list[dict]:
    """Rank items by TF-IDF cosine similarity to the query."""
    if not items:
        return []
    counts = [Counter(_features(item["text"], embedder)) for item in items]
    document_frequency = Counter(feature for count in counts for feature in count)
    total = len(items)

    def weigh(count: Counter) -> dict[str, float]:
        vector = {
            f: (1 + math.log(n)) * (math.log((1 + total) / (1 + document_frequency[f])) + 1)
            for f, n in count.items()
        }
        norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
        return {f: v / norm for f, v in vector.items()}

    query_vector = weigh(Counter(_features(query, embedder)))
    scored = []
    for item, count in zip(items, counts):
        vector = weigh(count)
        score = sum(weight * vector.get(f, 0.0) for f, weight in query_vector.items())
        if score >= min_score and score > 0:
            scored.append({**item, "score": round(score, 4)})
    return sorted(scored, key=lambda i: (-i["score"], i["id"]))[:top_k]


# --- Knowledge graph ----------------------------------------------------------


def build_graph(ontology: Ontology, sources: list[dict]) -> dict:
    """Instantiate entities and relationships from mapped record sources."""
    records = {s["source_id"]: s for s in sources if s["kind"] == "records"}
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    problems: list[str] = []
    rows_by_class: dict[str, list[tuple[str, dict]]] = {}

    for cls in ontology.classes.values():
        if not cls.source:
            continue
        source = records.get(cls.source)
        if source is None:
            problems.append(f"Class '{cls.name}': records source '{cls.source}' is not loaded.")
            continue
        if cls.key_column not in source["columns"]:
            problems.append(f"Class '{cls.name}': column '{cls.key_column}' is not in '{cls.source}'.")
            continue

        attributes = [a for a in ontology.attributes if a.domain == cls.id]
        for attribute in attributes:
            if attribute.column and attribute.column not in source["columns"]:
                problems.append(
                    f"Attribute '{attribute.name}': column '{attribute.column}' is not in '{cls.source}'."
                )

        for row in source["rows"]:
            key = str(row.get(cls.key_column) or "").strip()
            if not key:
                continue
            node_id = f"{cls.name}:{key}"
            nodes[node_id] = {
                "id": node_id,
                "class": cls.name,
                "key": key,
                "label": str(row.get(cls.label_column) or key) if cls.label_column else key,
                "attributes": {
                    a.name: row[a.column] for a in attributes if a.column and a.column in row
                },
                "source_id": source["source_id"],
                "content_hash": source["content_hash"],
                "run_id": source["run_id"],
            }
            rows_by_class.setdefault(cls.id, []).append((node_id, row))

    for relationship in ontology.relationships:
        if not relationship.column:
            continue
        target_class = ontology.classes[relationship.range].name
        dangling = 0
        for node_id, row in rows_by_class.get(relationship.domain, []):
            value = str(row.get(relationship.column) or "").strip()
            if not value:
                continue
            target = f"{target_class}:{value}"
            if target in nodes:
                edges.append({"from": node_id, "relationship": relationship.name, "to": target})
            else:
                dangling += 1
        if dangling:
            problems.append(
                f"Relationship '{relationship.name}': {dangling} row(s) point to a missing {target_class}."
            )

    return {"nodes": nodes, "edges": edges, "problems": problems}


def mentions(text: str, term: str) -> bool:
    """Whole-term, case-insensitive string match."""
    return bool(re.search(rf"(?<![\w-]){re.escape(term.lower())}(?![\w-])", text.lower()))


def query_graph(graph: dict, question: str, hops: int, max_nodes: int) -> dict:
    """Find entities named in the question and walk their relationships.

    This is a plain breadth-first traversal of the in-memory graph. It does not
    generate or run Cypher or any other query language.
    """
    nodes = graph["nodes"]
    seeds = [
        node_id
        for node_id, node in nodes.items()
        if mentions(question, node["key"]) or mentions(question, node["label"])
    ]
    matched_on = "entity name or key"
    if not seeds:
        words = set(tokenize(question))
        seeds = [i for i, n in nodes.items() if set(tokenize(n["class"])) <= words]
        matched_on = "class name"

    seeds = seeds[:max_nodes]
    distance = {seed: 0 for seed in seeds}
    queue = deque(seeds)
    while queue and len(distance) < max_nodes:
        current = queue.popleft()
        if distance[current] >= hops:
            continue
        for edge in graph["edges"]:
            for start, end in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
                if start == current and end not in distance and len(distance) < max_nodes:
                    distance[end] = distance[current] + 1
                    queue.append(end)

    edges = [e for e in graph["edges"] if e["from"] in distance and e["to"] in distance]
    return {
        "nodes": [nodes[node_id] for node_id in distance],
        "edges": edges,
        "query": {
            "type": "in-memory graph traversal (no Cypher)",
            "matched_on": matched_on if seeds else None,
            "seed_entities": seeds,
            "max_hops": hops,
            "node_limit": max_nodes,
        },
    }


def entity_text(node: dict, edges: list[dict]) -> str:
    parts = [f"{node['class']} {node['key']}"]
    if node["label"] != node["key"]:
        parts.append(f"label: {node['label']}")
    parts += [f"{name}: {value}" for name, value in node["attributes"].items()]
    parts += [
        f"{e['from']} {e['relationship']} {e['to']}"
        for e in edges
        if node["id"] in (e["from"], e["to"])
    ]
    return " | ".join(parts)
