from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM Providers
    gemini_api_key: str = ""
    groq_api_key: str = ""
    llm_provider: str = "gemini"
    fallback_llm_provider: str = "groq"
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_model: str = "openai/gpt-oss-20b"

    # Rate limits & resilience
    gemini_max_rpm: int = 12
    groq_max_rpm: int = 25
    llm_timeout_seconds: int = 20
    llm_max_retries: int = 2

    # Agent guardrails
    max_agent_steps: int = 8
    max_context_tokens: int = 6000
    default_autonomy_mode: str = "copilot"

    # Storage & MCP
    database_path: str = "/app/data/store.db"
    mcp_server_url: str = "http://mcp-server:8001/mcp"
    mcp_tool_timeout_seconds: float = 5.0
    mcp_tool_max_retries: int = 2

    # Security & Prompts
    prompt_version: str = "v1"
    enable_input_guard: bool = True
    enable_output_guard: bool = True
    enable_pii_redaction: bool = True

    # Observability
    otel_service_name: str = "ecommerce-support-agent"
    otel_exporter_otlp_endpoint: str = "http://otel-collector:4317"
    otel_enabled: bool = True

    # App
    app_env: str = "development"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
