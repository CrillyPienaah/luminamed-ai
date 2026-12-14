"""Application configuration using Pydantic Settings."""
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    """Application settings loaded from environment."""
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra='ignore'
    )
    
    # Application
    app_name: str = "LuminaMed-AI"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    
    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    
    # Security
    secret_key: str = "dev-secret-key"
    algorithm: str = "HS256"

    # API authentication. Comma-separated keys accepted in the X-API-Key header.
    # Empty means auth is disabled -- only safe for local development.
    api_keys: str = ""
    require_auth: bool = True

    # Rate limiting (per client IP, fixed window)
    rate_limit_requests: int = 20
    rate_limit_window_seconds: int = 60

    # CORS. Comma-separated origins; "*" is rejected when credentials are needed.
    cors_allow_origins: str = "http://localhost:3000"

    # Privacy: strip direct patient identifiers from DICOM headers before they
    # leave the process. Health data is regulated (PIPEDA/PHIPA/Law 25 in Canada,
    # Act 843 in Ghana) -- do not turn this off without a legal basis.
    strip_phi: bool = True

    # Database. SQLite locally; Railway and Heroku inject a DATABASE_URL, which
    # may use the legacy "postgres://" scheme -- normalise_database_url() fixes
    # that before SQLAlchemy sees it.
    database_url: str = "sqlite:///./luminamed.db"

    # Cache
    redis_url: str = "redis://localhost:6379/0"
    
    # Vector DB. Empty means retrieval is switched off, which is the honest
    # default for a deployed container: a localhost default is not a working
    # Qdrant, it is a connection attempt that fails on every single request
    # while reading like configuration. Production ran that way for a year and
    # generated ungrounded reports without ever raising. Set QDRANT_URL to turn
    # retrieval on; services/rag/vector_store.retrieval_enabled() gates it.
    qdrant_url: str = ""
    qdrant_api_key: Optional[str] = None
    qdrant_collection: str = "radiology_knowledge"
    
    # Model
    model_provider: str = "google"
    google_api_key: Optional[str] = None
    # NOTE: "-exp" models are preview builds. They carry low free-tier quotas
    # and are retired without notice; a quota rejection is retried with backoff
    # inside the client, which is a common cause of apparent hangs. Prefer a GA
    # model id in production.
    model_name: str = "gemini-2.0-flash-exp"
    model_temperature: float = 0.1
    max_tokens: int = 8192

    # Bound how long a single provider call may take and how often it retries.
    # Without these the client retries with exponential backoff until the
    # caller's own timeout fires, so the request dies with no useful error.
    llm_request_timeout_seconds: int = 90
    llm_max_retries: int = 2

    # Images are downscaled before being sent to the model. Phone screenshots
    # and full-resolution radiographs cost latency and tokens well past the
    # point where either adds diagnostic information.
    max_image_dimension: int = 1536
    
    # Medical AI
    use_multimodal: bool = True
    enable_verification: bool = True
    hallucination_threshold: float = 0.15
    confidence_threshold: float = 0.70
    
    # Upload
    max_upload_bytes: int = 52428800
    allowed_content_types: str = "image/png,image/jpeg,application/dicom"
    
    @property
    def allowed_content_types_list(self) -> list[str]:
        """Parse allowed content types."""
        return [ct.strip() for ct in self.allowed_content_types.split(",")]

    @property
    def api_keys_list(self) -> list[str]:
        """Parse accepted API keys."""
        return [k.strip() for k in self.api_keys.split(",") if k.strip()]

    @property
    def cors_allow_origins_list(self) -> list[str]:
        """Parse allowed CORS origins."""
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]


# Singleton pattern
_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get application settings (cached)."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings