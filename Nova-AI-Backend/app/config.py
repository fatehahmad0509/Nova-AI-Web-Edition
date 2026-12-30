"""Application configuration loaded from environment variables (.env)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central application settings, populated from the environment."""

    # Database
    database_url: str

    # Redis
    redis_url: str

    # JWT
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 1440
    refresh_token_expire_days: int = 30

    # Groq
    groq_api_key: str
    groq_model: str = "qwen/qwen3.8-27b"
    groq_temperature: float = 0.7
    groq_max_output_tokens: int = 700
    groq_system_prompt: str = "You are Nova, a helpful, friendly AI assistant."
    # Toggle for the web search (Tavily) tool (env: GROQ_WEB_SEARCH_ENABLED)
    groq_web_search_enabled: bool = True

    # Tavily (web search)
    tavily_api_key: str = ""

    # Brevo (transactional mail). Empty key is only allowed when environment == "development".
    brevo_api_key: str = ""
    mail_from_email: str = "noreply@nova-ai.app"
    mail_from_name: str = "Nova AI"

    # CORS
    frontend_origin: str = "http://localhost:3000"

    # Public backend URL (used to populate the "servers" field in openapi.json
    # so frontend tooling generated from the schema points at the right host).
    backend_url: str = "http://localhost:8000"

    # Vision (image understanding)
    # Checked against the DECODED image. Groq's official docs only state a
    # 20MB limit for image URLs; the 4MB figure quoted for base64 bodies comes
    # from secondary sources. 4MB decoded is ~5.33MB encoded, so if that 4MB
    # base64 cap is real, Groq will reject the largest images allowed here.
    max_image_size_mb: float = 4.0

    # App
    environment: str = "development"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def is_development(self) -> bool:
        """True only when ENVIRONMENT=development was set explicitly.

        The field default is "development", so an unset variable (e.g. forgotten on the host)
        must not count: it would print codes, log chat content at DEBUG and expose /docs.
        """
        return self.environment == "development" and "environment" in self.model_fields_set

    @property
    def dev_mail_console(self) -> bool:
        """Mail may be printed instead of sent only in an explicit development environment."""
        return self.is_development


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (loaded once per process)."""
    return Settings()


settings = get_settings()
