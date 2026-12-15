"""Graph retrieval with Cypher on Neo4j (GRAPH_BACKEND=neo4j).

MongoDB stays the source of truth. Before each query the user's graph is rebuilt
in Neo4j from the in-memory graph, then traversed with Cypher. That suits small
data only; a large graph would be loaded at ingestion instead.

Every node carries its owner and every statement filters on it. Ontology names
are stored as properties, never spliced into Cypher text.
"""

import logging
import threading

from app.config import settings
from app.services.retrieval_service import query_graph
from app.utils.errors import AppError

logger = logging.getLogger("app.neo4j")

CLEAR = "MATCH (n:Entity {owner: $owner}) DETACH DELETE n"
LOAD_NODES = (
    "UNWIND $nodes AS row "
    "CREATE (n:Entity {owner: $owner, id: row.id, class: row.class, key: row.key, label: row.label})"
)
LOAD_EDGES = (
    "UNWIND $edges AS row "
    "MATCH (a:Entity {owner: $owner, id: row.from}), (b:Entity {owner: $owner, id: row.to}) "
    "CREATE (a)-[:RELATED {name: row.relationship}]->(b)"
)
EDGES = (
    "MATCH (a:Entity {owner: $owner})-[r:RELATED]->(b:Entity {owner: $owner}) "
    "WHERE a.id IN $ids AND b.id IN $ids "
    "RETURN a.id AS source, r.name AS name, b.id AS target ORDER BY source, name, target"
)


def traversal_statement(hops: int) -> str:
    # A path length cannot be a Cypher parameter; int() keeps it a number.
    return (
        "MATCH (seed:Entity {owner: $owner}) WHERE seed.id IN $seeds "
        f"MATCH path = (seed)-[:RELATED*0..{int(hops)}]-(n:Entity {{owner: $owner}}) "
        "RETURN n.id AS id, min(length(path)) AS distance ORDER BY distance, id LIMIT $limit"
    )


class Neo4jGraph:
    def __init__(self) -> None:
        self._driver = None
        # Two requests must not interleave one user's rebuild and query.
        self._lock = threading.Lock()

    def _get_driver(self):
        if self._driver is None:
            if not settings.NEO4J_PASSWORD:
                raise AppError("GRAPH_BACKEND_ERROR", "NEO4J_PASSWORD is not set.", 503)
            try:
                from neo4j import GraphDatabase
            except ImportError:
                raise AppError(
                    "GRAPH_BACKEND_ERROR", "The neo4j package is not installed (requirements-optional.txt).", 503
                ) from None
            self._driver = GraphDatabase.driver(
                settings.NEO4J_URI,
                auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
                connection_timeout=settings.NEO4J_TIMEOUT_SECONDS,
                max_transaction_retry_time=settings.NEO4J_TIMEOUT_SECONDS,
            )
        return self._driver

    def _fail(self, exc: Exception) -> AppError:
        logger.error("Neo4j failed (%s)", type(exc).__name__)
        return AppError("GRAPH_BACKEND_ERROR", "Neo4j could not be queried. Check that it is running.", 503)

    def query(self, graph: dict, owner: str, question: str, hops: int, max_nodes: int) -> dict:
        """Same result shape as retrieval_service.query_graph, found with Cypher."""
        # Linking the question to entities is name matching in Python; with
        # zero hops query_graph does only that.
        linked = query_graph(graph, question, 0, max_nodes)["query"]
        seeds = linked["seed_entities"]
        traversal = traversal_statement(hops)

        def work(tx):
            tx.run(CLEAR, owner=owner)
            tx.run(LOAD_NODES, owner=owner, nodes=[
                {k: n[k] for k in ("id", "class", "key", "label")} for n in graph["nodes"].values()
            ])
            tx.run(LOAD_EDGES, owner=owner, edges=graph["edges"])
            ids = [r["id"] for r in tx.run(traversal, owner=owner, seeds=seeds, limit=max_nodes)]
            edges = [
                {"from": r["source"], "relationship": r["name"], "to": r["target"]}
                for r in tx.run(EDGES, owner=owner, ids=ids)
            ]
            return ids, edges

        with self._lock:
            try:
                with self._get_driver().session() as session:
                    ids, edges = session.execute_write(work)
            except AppError:
                raise
            except Exception as exc:
                raise self._fail(exc) from exc

        return {
            "nodes": [graph["nodes"][i] for i in ids],
            "edges": edges,
            "query": {
                "type": "Neo4j Cypher traversal",
                "matched_on": linked["matched_on"],
                "seed_entities": seeds,
                "max_hops": hops,
                "node_limit": max_nodes,
                # Exactly the statements that ran to retrieve the result.
                "cypher": [traversal, EDGES],
                "parameters": {"seeds": seeds, "limit": max_nodes, "ids": ids},
            },
        }

    def clear(self, owner: str) -> None:
        """Remove a user's copy, for example after a source is deleted."""
        try:
            with self._get_driver().session() as session:
                session.run(CLEAR, owner=owner).consume()
        except Exception as exc:  # the next query rebuilds it anyway
            logger.warning("Could not clear the Neo4j copy (%s)", type(exc).__name__)

    def close(self) -> None:
        if self._driver is not None:
            self._driver.close()
            self._driver = None


neo4j_graph = Neo4jGraph()
