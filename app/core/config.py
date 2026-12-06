"""Application settings loaded from environment (and optional .env file).

All secrets come from env vars only. `deploy/.env.example` lists the keys;
never commit a populated `.env`.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- runtime ---
    app_env: str = "dev"  # dev | test | production
    log_level: str = "INFO"
    api_prefix: str = "/api"
    # Agent engine selected for chat turns. Only "native" ships today; an
    # unknown value falls back to native and is reported by /api/agent/runtime.
    agent_runtime: str = "native"

    # --- database ---
    database_url: str = "postgresql+asyncpg://localhost:5432/xinqidian_dev"
    database_readonly_url: str | None = None
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # --- redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- auth ---
    jwt_secret: str = "dev-insecure-secret-change-me-0123456789abcdef"
    jwt_ttl_hours: int = 168
    cookie_secure: bool = False
    cors_origins: str = "http://localhost:5173"
    post_login_redirect: str = "/"

    # --- feishu ---
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_redirect_uri: str = "http://localhost:8000/api/auth/feishu/callback"
    # Optional bot webhook for approval / report notifications; empty = disabled.
    feishu_webhook_url: str = ""

    # --- llm / embedding ---
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model_default: str = "deepseek-chat"
    llm_model_reasoner: str = "deepseek-reasoner"
    llm_timeout_s: int = 120
    llm_max_tokens: int = 2400
    llm_max_tokens_report: int = 3200
    # CNY per 1M tokens; local Ollama deployments can set 0.
    llm_price_input_cny_per_m: float = 2.0
    llm_price_output_cny_per_m: float = 8.0
    agent_max_history: int = 12

    embedding_provider: str = "openai_compat"  # openai_compat | ollama | fake
    embedding_base_url: str = "http://localhost:11434/v1"
    embedding_model: str = "bge-m3"
    embedding_dim: int = 1024
    rerank_base_url: str = ""
    rerank_model: str = "bge-reranker-v2-m3"

    # --- ingest / knowledge ---
    ingest_token: str = ""
    kb_root: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
