from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(_ROOT / ".env"), ".env", "../.env"),
        extra="ignore",
    )

    app_env: str = "local"
    app_name: str = "Luna"
    secret_key: str = "change-me"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080"

    database_url: str = "postgresql+psycopg://rag:rag@localhost:5432/agentic_rag"

    openai_api_key: str = ""
    openai_model: str = "gpt-5.6"
    openai_base_url: str = "https://api.openai.com/v1"

    dashscope_api_key: str = ""
    dashscope_base_url: str = "https://dashscope.aliyuncs.com/api/v1"
    embedding_model: str = "tongyi-embedding-vision-flash"
    embedding_dim: int = 768
    rerank_model: str = "qwen3-rerank"

    tavily_api_key: str = ""

    retrieval_top_k: int = 20
    rerank_top_n: int = 6
    chunk_size: int = 800
    chunk_overlap: int = 120
    context_window_tokens: int = 32000
    short_term_turns: int = 12

    upload_dir: str = "./uploads"
    gcs_bucket: str = ""
    gcp_project: str = ""
    gcp_region: str = "us-central1"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
