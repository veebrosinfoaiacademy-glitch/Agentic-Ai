"""Ingestion and storage of knowledge sources and ontologies.

Every query carries the owner's id in its filter, the same rule conversations
and documents follow: another user's source is indistinguishable from a
missing one.
"""

import csv
import io
import json
import logging
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from pymongo.errors import DocumentTooLarge, PyMongoError

from app.config import settings
from app.database import get_knowledge_collection, get_ontologies_collection
from app.services.document_service import _read_with_limit, document_service
from app.services.neo4j_graph import neo4j_graph
from app.services.ontology_service import validate_ontology
from app.services.retrieval_service import chunk_text
from app.utils.errors import AppError
from app.utils.security import content_fingerprint

logger = logging.getLogger("app.knowledge")

SAMPLE_DIRECTORY = Path(__file__).resolve().parents[2] / "sample_data"
RECORD_EXTENSIONS = (".csv", ".json")
DOCUMENT_EXTENSIONS = (".txt", ".md", ".pdf", ".docx")
ONTOLOGY_NAMES = ("active", "reference")


def _invalid(message: str, details: object = None) -> AppError:
    return AppError("KNOWLEDGE_SOURCE_INVALID", message, 422, details)


def _database_error(exc: PyMongoError) -> AppError:
    logger.error("Knowledge storage failed (%s)", type(exc).__name__)
    return AppError("DATABASE_ERROR", "Could not access stored knowledge. Please try again.", 503)


def source_id_for(filename: str) -> str:
    stem = PurePosixPath(PureWindowsPath(filename).name).stem.lower()
    slug = re.sub(r"[^a-z0-9_-]+", "_", stem).strip("_")[:60]
    if not slug:
        raise _invalid("The file name must contain letters or numbers.")
    return slug


def parse_records(data: bytes, extension: str) -> tuple[list[str], list[dict]]:
    """Read CSV (with a header row) or a JSON array of flat objects."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _invalid("Record files must be UTF-8 text.") from None

    if extension == ".json":
        try:
            rows = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise _invalid(f"Not valid JSON: {exc}") from None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise _invalid("A JSON record file must be an array of objects.")
        if any(isinstance(v, (dict, list)) for r in rows for v in r.values()):
            raise _invalid("Record values must be plain values, not nested objects or arrays.")
        rows = [{str(k): "" if v is None else str(v) for k, v in r.items()} for r in rows]
        columns = list(dict.fromkeys(k for r in rows for k in r))
    else:
        try:
            reader = csv.reader(io.StringIO(text), strict=True)
            table = [line for line in reader if any(cell.strip() for cell in line)]
        except csv.Error as exc:
            raise _invalid(f"Not valid CSV: {exc}") from None
        columns = [c.strip() for c in table[0]] if table else []
        if columns and (not all(columns) or len(set(columns)) != len(columns)):
            raise _invalid("The CSV header row needs unique, non-empty column names.")
        if any(len(line) != len(columns) for line in table[1:]):
            raise _invalid("Every CSV row must have as many values as the header row.")
        rows = [dict(zip(columns, (c.strip() for c in line))) for line in table[1:]]

    if not rows:
        raise _invalid("The file contains no records.")
    if len(rows) > settings.KNOWLEDGE_MAX_RECORDS:
        raise _invalid(f"At most {settings.KNOWLEDGE_MAX_RECORDS} records are allowed per source.")
    return columns, rows


class _Bytes:
    """Gives bytes already in memory the shape of an upload."""

    def __init__(self, filename: str, data: bytes) -> None:
        self.filename = filename
        self.content_type = None
        self._stream = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)


class KnowledgeService:
    """Ingest, list and delete sources; store and load ontologies."""

    async def ingest(self, user_id: str, upload, run_id: str | None = None, origin: str = "upload") -> dict:
        data = await _read_with_limit(upload, settings.max_upload_bytes)
        filename = PureWindowsPath(PurePosixPath(upload.filename or "").name).name
        extension = PurePosixPath(filename).suffix.lower()
        source_id = source_id_for(filename)

        source: dict = {
            "user_id": user_id,
            "source_id": source_id,
            "filename": filename,
            "origin": origin,
            "content_hash": content_fingerprint(data),
            "run_id": run_id or uuid.uuid4().hex,
            "ingested_at": datetime.now(UTC),
        }

        if extension in RECORD_EXTENSIONS:
            columns, rows = parse_records(data, extension)
            source.update(kind="records", columns=columns, rows=rows, config={})
        elif extension in DOCUMENT_EXTENSIONS:
            # Same validation and extractors as /api/documents/upload.
            document = await document_service.process_upload(_Bytes(filename, data))
            config = {"chunk_size": settings.RAG_CHUNK_SIZE, "chunk_overlap": settings.RAG_CHUNK_OVERLAP}
            chunks = chunk_text(document.text, config["chunk_size"], config["chunk_overlap"])
            source.update(kind="document", chunks=chunks, config=config)
        else:
            supported = ", ".join(DOCUMENT_EXTENSIONS + RECORD_EXTENSIONS)
            raise AppError("DOCUMENT_TYPE_NOT_SUPPORTED", f"Unsupported file type. Supported: {supported}", 415)

        try:
            collection = get_knowledge_collection()
            key = {"user_id": user_id, "source_id": source_id}
            existing = collection.find_one(key)
            if (
                existing
                and existing["content_hash"] == source["content_hash"]
                and existing["config"] == source["config"]
            ):
                # Same bytes, same chunking: keep the original lineage.
                return {**self.summary(existing), "status": "unchanged"}
            if not existing and len(list(collection.find({"user_id": user_id}))) >= settings.KNOWLEDGE_MAX_SOURCES:
                raise _invalid(f"At most {settings.KNOWLEDGE_MAX_SOURCES} sources are allowed.")
            collection.replace_one(key, source, upsert=True)
        except DocumentTooLarge:
            raise _invalid("This file is too large to store as one source. Split it.") from None
        except PyMongoError as exc:
            raise _database_error(exc) from exc

        logger.info("Ingested %s source in run %s", source["kind"], source["run_id"])
        return {**self.summary(source), "status": "replaced" if existing else "added"}

    @staticmethod
    def summary(source: dict) -> dict:
        keys = ("source_id", "kind", "filename", "origin", "content_hash", "run_id", "ingested_at", "config")
        result = {key: source[key] for key in keys}
        result["items"] = len(source["chunks"] if source["kind"] == "document" else source["rows"])
        return result

    def sources(self, user_id: str) -> list[dict]:
        try:
            found = list(get_knowledge_collection().find({"user_id": user_id}))
        except PyMongoError as exc:
            raise _database_error(exc) from exc
        return sorted(found, key=lambda s: s["source_id"])

    def source(self, user_id: str, source_id: str) -> dict:
        try:
            found = get_knowledge_collection().find_one({"user_id": user_id, "source_id": source_id})
        except PyMongoError as exc:
            raise _database_error(exc) from exc
        if not found:
            raise AppError("KNOWLEDGE_SOURCE_NOT_FOUND", "Source not found.", 404)
        return found

    def delete(self, user_id: str, source_id: str) -> None:
        self.source(user_id, source_id)
        try:
            get_knowledge_collection().delete_one({"user_id": user_id, "source_id": source_id})
        except PyMongoError as exc:
            raise _database_error(exc) from exc
        if settings.GRAPH_BACKEND == "neo4j":
            neo4j_graph.clear(user_id)

    def save_ontology(self, user_id: str, name: str, content: str) -> list[str]:
        """Store an ontology only if it validates. Returns any warnings."""
        validation = validate_ontology(content)
        if not validation.valid:
            raise AppError("ONTOLOGY_INVALID", "The ontology is not valid.", 422, validation.errors)
        key = {"user_id": user_id, "name": name}
        try:
            get_ontologies_collection().replace_one(
                key, {**key, "content": content, "updated_at": datetime.now(UTC)}, upsert=True
            )
        except PyMongoError as exc:
            raise _database_error(exc) from exc
        return validation.warnings

    def ontology_text(self, user_id: str, name: str) -> str | None:
        try:
            found = get_ontologies_collection().find_one({"user_id": user_id, "name": name})
        except PyMongoError as exc:
            raise _database_error(exc) from exc
        return found["content"] if found else None

    async def load_samples(self, user_id: str) -> list[dict]:
        """Ingest the bundled SAMPLE files as one run."""
        run_id = uuid.uuid4().hex
        loaded = []
        for path in sorted((SAMPLE_DIRECTORY / "sources").iterdir()):
            upload = _Bytes(path.name, path.read_bytes())
            loaded.append(await self.ingest(user_id, upload, run_id=run_id, origin="sample"))
        for name in ONTOLOGY_NAMES:
            content = (SAMPLE_DIRECTORY / f"ontology_{name}.jsonld").read_text(encoding="utf-8")
            self.save_ontology(user_id, name, content)
        return loaded


knowledge_service = KnowledgeService()
