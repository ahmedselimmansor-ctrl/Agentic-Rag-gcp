from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT = Path(__file__).resolve().parents[2]

# DashScope is deployed as two independent regions with separate hosts and data
# residency. Models are NOT available in both: tongyi-embedding-vision-* are
# Singapore-only, multimodal-embedding-v1 is Beijing-only. Pointing at the wrong
# host is a silent 4xx that used to degrade into hash embeddings.
DASHSCOPE_HOSTS = {
    "intl": "https://dashscope-intl.aliyuncs.com/api/v1",
    "cn": "https://dashscope.aliyuncs.com/api/v1",
}

# Fixed output dimensions per embedding model. Used to reject a config where
# EMBEDDING_DIM disagrees with the model, which would make every insert fail at
# runtime against a fixed-width pgvector column.
EMBEDDING_MODEL_DIMS = {
    "tongyi-embedding-vision-flash": 768,
    "tongyi-embedding-vision-plus": 1152,
    "multimodal-embedding-v1": 1024,
}

# Region each embedding model is actually served from.
EMBEDDING_MODEL_REGION = {
    "tongyi-embedding-vision-flash": "intl",
    "tongyi-embedding-vision-plus": "intl",
    "multimodal-embedding-v1": "cn",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(_ROOT / ".env"), ".env", "../.env"),
        extra="ignore",
    )

    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_name: str = "Luna"
    app_version: str = "2.0.0"
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    # ── Security ────────────────────────────────────────────────────────────
    secret_key: str = "change-me"
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 14
    # scrypt cost. n=2**15 keeps a hash around ~100ms on a Cloud Run vCPU.
    scrypt_n: int = 2**15
    scrypt_r: int = 8
    scrypt_p: int = 1
    allow_registration: bool = True

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080"

    database_url: str = "postgresql+psycopg://rag:rag@localhost:5432/agentic_rag"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800

    # ── Generation ──────────────────────────────────────────────────────────
    openai_api_key: str = ""
    # gpt-5.6 is the alias for Sol (the frontier tier). Luna is the fast,
    # high-volume tier and is what this workload actually wants.
    openai_model: str = "gpt-5.6-luna"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_seconds: float = 120.0
    openai_max_retries: int = 2
    generation_temperature: float = 0.4
    max_output_tokens: int = 2048

    # ── Embedding / rerank (Alibaba Cloud Model Studio) ─────────────────────
    dashscope_api_key: str = ""
    dashscope_region: Literal["intl", "cn"] = "intl"
    # Empty means "derive from region"; set explicitly only to override.
    dashscope_base_url: str = ""
    embedding_model: str = "tongyi-embedding-vision-flash"
    embedding_dim: int = 768
    embedding_batch_size: int = 16  # API caps content elements at 20 per call
    rerank_model: str = "qwen3-rerank"
    rerank_max_documents: int = 100  # API caps at 500
    rerank_max_document_chars: int = 8000  # ~4k token cap per document
    dashscope_timeout_seconds: float = 45.0
    dashscope_max_retries: int = 3

    # When true, a configured-but-failing embedding provider raises instead of
    # silently degrading to deterministic local vectors. Always on outside local.
    strict_embeddings: bool = True

    tavily_api_key: str = ""
    web_search_timeout_seconds: float = 20.0

    # ── Retrieval ───────────────────────────────────────────────────────────
    retrieval_top_k: int = 20
    rerank_top_n: int = 6
    hnsw_ef_search: int = 100
    chunk_tokens: int = 400
    chunk_overlap_tokens: int = 60
    context_window_tokens: int = 32000
    short_term_turns: int = 12
    max_message_chars: int = 16000
    # CRAG: below this mean rerank score the retrieval is treated as weak and
    # the agent falls back to a web search.
    retrieval_grade_threshold: float = 0.25
    enable_query_rewrite: bool = True
    enable_corrective_web: bool = True

    # ── Limits / quotas ─────────────────────────────────────────────────────
    rate_limit_chat_per_minute: int = 20
    rate_limit_search_per_minute: int = 60
    rate_limit_upload_per_hour: int = 60
    rate_limit_auth_per_minute: int = 10
    max_concurrent_streams_per_user: int = 3
    daily_token_quota: int = 500_000
    max_upload_bytes: int = 25 * 1024 * 1024

    # ── Storage ─────────────────────────────────────────────────────────────
    upload_dir: str = "./uploads"
    gcs_bucket: str = ""
    gcp_project: str = ""
    gcp_region: str = "us-central1"

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard_origin(cls, v: str) -> str:
        if "*" in v:
            raise ValueError("CORS_ORIGINS must list explicit origins; '*' is not allowed")
        return v

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        expected = EMBEDDING_MODEL_DIMS.get(self.embedding_model)
        if expected and self.embedding_dim != expected:
            raise ValueError(
                f"EMBEDDING_DIM={self.embedding_dim} but {self.embedding_model} emits "
                f"{expected}-d vectors. The pgvector column is fixed-width, so this "
                f"would fail on every insert."
            )

        region = EMBEDDING_MODEL_REGION.get(self.embedding_model)
        if region and region != self.dashscope_region and not self.dashscope_base_url:
            raise ValueError(
                f"{self.embedding_model} is only served from the "
                f"'{region}' DashScope region but DASHSCOPE_REGION={self.dashscope_region}. "
                f"Set DASHSCOPE_REGION={region} or override DASHSCOPE_BASE_URL."
            )

        if self.is_production:
            if self.secret_key in {"", "change-me"} or len(self.secret_key) < 32:
                raise ValueError(
                    "SECRET_KEY must be set to a random value of at least 32 chars in production"
                )
            if not self.cors_origin_list:
                raise ValueError("CORS_ORIGINS must be set in production")
            if any(o.startswith("http://") for o in self.cors_origin_list):
                raise ValueError("CORS_ORIGINS must use https in production")
            if not self.strict_embeddings:
                raise ValueError("STRICT_EMBEDDINGS cannot be disabled in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def resolved_dashscope_base_url(self) -> str:
        return (self.dashscope_base_url or DASHSCOPE_HOSTS[self.dashscope_region]).rstrip("/")

    @property
    def embeddings_configured(self) -> bool:
        return bool(self.dashscope_api_key)

    @property
    def generation_configured(self) -> bool:
        return bool(self.openai_api_key)

    @cached_property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
