"""Centralised application configuration.

Every environment variable the app needs is declared here exactly once.
Nothing else in the codebase should call os.environ directly — import
`settings` from this module instead. That gives us one place to look when
we ask "where does this value come from?".
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Application ----
    APP_NAME: str = "AI Productivity Agents API"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = True

    # ---- Groq (required from Phase 4 onwards) ----
    # No default value: a fake API key is worse than no API key, because it
    # turns a clear "missing config" error into a confusing "401 from Groq".
    GROQ_API_KEY: str | None = None
    GROQ_MODEL: str = "llama-3.3-70b-versatile"

    # Transport settings — infrastructure concerns, so they belong here.
    # Sampling settings like temperature and max tokens are NOT here: those
    # are per-task decisions each agent makes (a code reviewer wants low
    # temperature, a blog writer wants higher), so they are method arguments.
    GROQ_TIMEOUT_SECONDS: float = 30.0
    GROQ_MAX_RETRIES: int = 2

    # ---- Model provider ----
    # "ollama" runs a local model; no text leaves the machine.
    LLM_PROVIDER: Literal["groq", "ollama"] = "groq"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen3:1.7b"
    OLLAMA_TIMEOUT_SECONDS: float = 300.0
    # "none" switches off a reasoning model's thinking, which is slow on a CPU.
    OLLAMA_REASONING_EFFORT: str = "none"

    # Offers the "CrewAI agent chooses" mode in the UI. Needs crewai installed.
    CREW_ENABLED: bool = False

    # ---- Graph backend ----
    # "neo4j" traverses with Cypher; "memory" needs no graph database.
    GRAPH_BACKEND: Literal["memory", "neo4j"] = "memory"
    NEO4J_URI: str = "bolt://localhost:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str | None = None
    NEO4J_TIMEOUT_SECONDS: float = 15.0

    # ---- MongoDB Atlas (required from Phase 3 onwards) ----
    MONGODB_URI: str | None = None
    MONGODB_DB_NAME: str = "ai_productivity_agents"

    # ---- Authentication (required from Phase 8 onwards) ----
    JWT_SECRET: str | None = None
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440

    # ---- CORS ----
    # Stored as a comma-separated string rather than a list. pydantic-settings
    # tries to JSON-decode list fields, so `CORS_ORIGINS=http://localhost:5173`
    # in a .env file would raise a parse error. Splitting it ourselves keeps
    # the .env file readable.
    CORS_ORIGINS: str = "http://localhost:5173"

    # ---- AI usage limits ----
    # Per-user ceilings on AI requests, guarding provider spend. 0 disables a
    # limit entirely. Defaults are generous so development is unaffected until
    # real values are set.
    AI_RATE_LIMIT_PER_HOUR: int = 100
    AI_RATE_LIMIT_PER_DAY: int = 500

    # How long spent usage windows are kept before MongoDB's TTL monitor
    # removes them. Two days covers the longest window (daily) with margin.
    USAGE_RETENTION_DAYS: int = 2

    # ---- Uploads ----
    # Caps the uploaded FILE. Reused for documents rather than adding a second
    # size setting — two knobs for one limit is how they drift apart.
    MAX_UPLOAD_MB: int = 10

    # Caps the TEXT EXTRACTED from that file, which is a different limit: a
    # 2 MB PDF can yield far more text than a 2 MB image-heavy one, and it is
    # the character count, not the file size, that reaches the model later.
    DOCUMENT_MAX_EXTRACTED_CHARACTERS: int = 100_000

    # ---- Knowledge agent: RAG, CSL and agent ----
    RAG_CHUNK_SIZE: int = Field(default=800, ge=100, le=8000)
    RAG_CHUNK_OVERLAP: int = Field(default=100, ge=0, le=2000)
    RAG_EMBEDDER: Literal["tfidf", "char_ngram"] = "tfidf"
    RAG_TOP_K: int = Field(default=4, ge=1, le=20)
    RAG_MIN_SCORE: float = Field(default=0.08, ge=0, le=1)
    GRAPH_MAX_HOPS: int = Field(default=2, ge=0, le=4)
    GRAPH_MAX_NODES: int = Field(default=25, ge=1, le=200)
    AGENT_MAX_STEPS: int = Field(default=4, ge=1, le=8)
    KNOWLEDGE_MAX_SOURCES: int = 50
    KNOWLEDGE_MAX_RECORDS: int = 2000

    # Example pass marks, not agreed requirements. Change them to suit.
    EVAL_FAITHFULNESS_MIN: float = 0.90
    EVAL_RELEVANCY_MIN: float = 0.85
    EVAL_HALLUCINATION_MAX: float = 0.10
    EVAL_CONTEXT_PRECISION_MIN: float = 0.50
    EVAL_CONTEXT_RECALL_MIN: float = 0.50
    ONTOLOGY_ENTITY_COVERAGE_MIN: float = 0.90
    ONTOLOGY_RELATIONSHIP_COVERAGE_MIN: float = 0.85
    ONTOLOGY_ATTRIBUTE_COVERAGE_MIN: float = 0.85

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS_ORIGINS split into the list FastAPI's middleware expects."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def max_upload_bytes(self) -> int:
        """MAX_UPLOAD_MB converted to bytes, for comparing against file sizes."""
        return self.MAX_UPLOAD_MB * 1024 * 1024

    # RFC 7518 section 3.2: an HMAC key for HS256 should be at least as long
    # as the hash output, i.e. 32 bytes. A short secret is brute-forceable,
    # and forging a token is equivalent to logging in as anyone.
    MIN_JWT_SECRET_BYTES: int = 32

    def jwt_secret_is_weak(self) -> bool:
        """True when JWT_SECRET is set but shorter than the recommended length."""
        secret = self.JWT_SECRET
        return bool(secret) and len(secret.encode()) < self.MIN_JWT_SECRET_BYTES

    def missing_secrets(self) -> list[str]:
        """Names of secrets that are not configured yet.

        Used only to print a startup warning. These are optional during
        Phase 2 and become required as later phases land.
        """
        required = {
            "GROQ_API_KEY": self.GROQ_API_KEY,
            "MONGODB_URI": self.MONGODB_URI,
            "JWT_SECRET": self.JWT_SECRET,
        }
        return [name for name, value in required.items() if not value]


@lru_cache
def get_settings() -> Settings:
    """Return the settings singleton.

    lru_cache means the .env file is read once per process rather than on
    every import, and every module shares the same object.
    """
    return Settings()


settings = get_settings()
