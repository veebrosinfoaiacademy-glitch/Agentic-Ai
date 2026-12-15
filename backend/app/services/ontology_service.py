"""Ontology parsing, validation and coverage (the CSL semantic model).

The format is a small, documented subset of JSON-LD (see docs/knowledge.md).
It is not a full JSON-LD processor or OWL reasoner: it reads `@context` and a
flat `@graph` of classes, object properties and datatype properties.

Pure functions only: no database, HTTP or model calls.
"""

import json
from dataclasses import dataclass, field

MAX_ONTOLOGY_CHARACTERS = 200_000

CLASS_TYPE = "owl:Class"
RELATIONSHIP_TYPE = "owl:ObjectProperty"
ATTRIBUTE_TYPE = "owl:DatatypeProperty"
_TYPES = (CLASS_TYPE, RELATIONSHIP_TYPE, ATTRIBUTE_TYPE)


@dataclass
class OntologyClass:
    id: str
    name: str
    # Mapping to a records source. All optional: a class without a mapping is
    # valid ontology but contributes no entities to the graph.
    source: str | None = None
    key_column: str | None = None
    label_column: str | None = None


@dataclass
class OntologyProperty:
    id: str
    name: str
    domain: str
    range: str | None = None  # relationships only
    column: str | None = None


@dataclass
class Ontology:
    classes: dict[str, OntologyClass] = field(default_factory=dict)
    relationships: list[OntologyProperty] = field(default_factory=list)
    attributes: list[OntologyProperty] = field(default_factory=list)


@dataclass
class Validation:
    ontology: Ontology | None
    errors: list[str]
    warnings: list[str]

    @property
    def valid(self) -> bool:
        return not self.errors


def _local_name(identifier: str) -> str:
    return identifier.split("#")[-1].split("/")[-1].split(":")[-1]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _reference(value: object) -> str | None:
    """Accept either "ex:Order" or {"@id": "ex:Order"}."""
    if isinstance(value, dict):
        value = value.get("@id")
    return _text(value)


def validate_ontology(content: str) -> Validation:
    """Parse and check an ontology, collecting every problem found."""
    errors: list[str] = []
    warnings: list[str] = []

    if len(content) > MAX_ONTOLOGY_CHARACTERS:
        return Validation(None, [f"Ontology exceeds {MAX_ONTOLOGY_CHARACTERS:,} characters."], [])

    try:
        document = json.loads(content)
    except json.JSONDecodeError as exc:
        return Validation(None, [f"Not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}."], [])
    except RecursionError:
        return Validation(None, ["Not valid JSON: nesting is too deep."], [])

    if not isinstance(document, dict):
        return Validation(None, ["The top level must be a JSON object with '@context' and '@graph'."], [])

    context = document.get("@context")
    if not isinstance(context, dict):
        errors.append("'@context' is required and must be an object of prefix -> IRI.")
        context = {}
    graph = document.get("@graph")
    if not isinstance(graph, list) or not graph:
        errors.append("'@graph' is required and must be a non-empty array.")
        return Validation(None, errors, warnings)

    ontology = Ontology()
    seen: set[str] = set()
    properties: list[tuple[str, dict, str]] = []

    for index, node in enumerate(graph):
        where = f"@graph[{index}]"
        if not isinstance(node, dict):
            errors.append(f"{where} must be an object.")
            continue
        identifier = _text(node.get("@id"))
        if not identifier:
            errors.append(f"{where} has no '@id'.")
            continue
        where = f"{where} ({identifier})"
        if identifier in seen:
            errors.append(f"{where} repeats an '@id' used earlier.")
            continue
        seen.add(identifier)

        prefix = identifier.split(":", 1)[0] if ":" in identifier else None
        if prefix and prefix not in context and not identifier.startswith(("http:", "https:", "urn:")):
            errors.append(f"{where} uses prefix '{prefix}' that '@context' does not declare.")

        node_type = node.get("@type")
        if node_type not in _TYPES:
            errors.append(f"{where} has '@type' {node_type!r}; expected one of {', '.join(_TYPES)}.")
            continue

        name = _text(node.get("rdfs:label")) or _local_name(identifier)
        if node_type == CLASS_TYPE:
            cls = OntologyClass(
                id=identifier,
                name=name,
                source=_text(node.get("csl:source")),
                key_column=_text(node.get("csl:keyColumn")),
                label_column=_text(node.get("csl:labelColumn")),
            )
            if cls.source and not cls.key_column:
                errors.append(f"{where} maps to source '{cls.source}' but has no 'csl:keyColumn'.")
            ontology.classes[identifier] = cls
        else:
            properties.append((where, node, name))

    for where, node, name in properties:
        domain = _reference(node.get("rdfs:domain"))
        if domain not in ontology.classes:
            errors.append(f"{where} needs an 'rdfs:domain' naming a declared class (got {domain!r}).")
            continue
        prop = OntologyProperty(
            id=node["@id"].strip(), name=name, domain=domain, column=_text(node.get("csl:column"))
        )
        if node["@type"] == RELATIONSHIP_TYPE:
            prop.range = _reference(node.get("rdfs:range"))
            if prop.range not in ontology.classes:
                errors.append(f"{where} needs an 'rdfs:range' naming a declared class (got {prop.range!r}).")
                continue
            ontology.relationships.append(prop)
        else:
            ontology.attributes.append(prop)

    if not ontology.classes:
        errors.append("No classes: declare at least one 'owl:Class'.")
    for cls in ontology.classes.values():
        if not cls.source:
            warnings.append(f"Class '{cls.name}' has no 'csl:source', so it adds no entities to the graph.")

    return Validation(None if errors else ontology, errors, warnings)


def _triples(ontology: Ontology) -> tuple[set, set, set]:
    """Classes, relationships and attributes as comparable, lower-cased keys."""
    name = {cid: c.name.lower() for cid, c in ontology.classes.items()}
    classes = set(name.values())
    relationships = {(name[r.domain], r.name.lower(), name[r.range]) for r in ontology.relationships}
    attributes = {(name[a.domain], a.name.lower()) for a in ontology.attributes}
    return classes, relationships, attributes


def coverage(candidate: Ontology, reference: Ontology, thresholds: dict[str, float]) -> list[dict]:
    """How much of the reference ontology the candidate contains.

    coverage = |reference items also in candidate| / |reference items|, matched
    by label, case-insensitively. A relationship matches only when its domain,
    name and range all match; an attribute when its class and name match.
    """
    report = []
    for metric, have, wanted in zip(
        ("entity", "relationship", "attribute"), _triples(candidate), _triples(reference)
    ):
        matched = have & wanted
        value = len(matched) / len(wanted) if wanted else None
        report.append(
            {
                "metric": f"{metric}_coverage",
                "value": None if value is None else round(value, 3),
                "matched": len(matched),
                "expected": len(wanted),
                "missing": sorted(
                    item if isinstance(item, str) else " ".join(item) for item in wanted - have
                ),
                "threshold": thresholds[metric],
                "passed": None if value is None else value >= thresholds[metric],
            }
        )
    return report
