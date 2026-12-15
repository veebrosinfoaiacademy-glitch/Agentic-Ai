"""Read the ontology as real RDF (rdflib) and export it as Turtle.

rdflib fetches remote JSON-LD contexts, and an ontology is user input. Only the
top-level context's plain string mappings are passed on, and every nested
`@context` or `@import` is dropped, so parsing never touches the network.
"""

import json

from rdflib import Graph
from rdflib.namespace import OWL, RDF

from app.utils.errors import AppError

_BLOCKED = ("@context", "@import")


def _strip(value: object) -> object:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in _BLOCKED}
    if isinstance(value, list):
        return [_strip(item) for item in value]
    return value


def to_rdf(content: str) -> dict:
    """Parse an already validated ontology into triples."""
    document = json.loads(content)
    context = {
        key: value
        for key, value in document["@context"].items()
        if isinstance(value, str) and not key.startswith("@")
    }
    safe = {"@context": context, "@graph": _strip(document["@graph"])}

    graph = Graph()
    try:
        graph.parse(data=json.dumps(safe), format="json-ld")
        for prefix, iri in context.items():
            graph.bind(prefix, iri)
        turtle = graph.serialize(format="turtle")
    except Exception as exc:
        raise AppError("ONTOLOGY_INVALID", "The ontology could not be read as RDF.", 422, [str(exc)[:300]]) from exc

    count = lambda kind: len(set(graph.subjects(RDF.type, kind)))  # noqa: E731
    return {
        "triples": len(graph),
        "classes": count(OWL.Class),
        "object_properties": count(OWL.ObjectProperty),
        "datatype_properties": count(OWL.DatatypeProperty),
        "turtle": turtle,
    }
