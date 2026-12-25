import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, Field
from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=ENV_FILE, override=False)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.lower() == "true"


def _first_configured_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value and value.strip():
            return value.strip()
    return None


def _selected_ai_provider() -> str | None:
    provider = (_first_configured_env("AI_PROVIDER") or "").lower()
    if not provider:
        return None  # Preserve existing AI_* and provider-alias configurations.
    if provider not in {"openai", "openrouter"}:
        raise ValueError("AI_PROVIDER must be openai or openrouter.")
    return provider


def _configured_ai_api_key() -> str | None:
    provider = _selected_ai_provider()
    if provider:
        # Never send another provider's key to the selected endpoint.
        return _first_configured_env("OPENAI_API_KEY" if provider == "openai" else "OPENROUTER_API_KEY")
    # AI_API_KEY is the provider-neutral choice; provider-specific aliases ease migration.
    return _first_configured_env(
        "AI_API_KEY",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
    )


def _configured_ai_base_url() -> str | None:
    provider = _selected_ai_provider()
    if provider:
        return "https://api.openai.com/v1" if provider == "openai" else "https://openrouter.ai/api/v1"
    explicit_url = _first_configured_env("AI_BASE_URL", "GROQ_BASE_URL", "OPENROUTER_BASE_URL")
    if explicit_url:
        return explicit_url.rstrip("/")
    if _first_configured_env("GROQ_API_KEY", "GROQ_MODEL"):
        return "https://api.groq.com/openai/v1"
    if _first_configured_env("OPENROUTER_API_KEY", "OPENROUTER_MODEL"):
        return "https://openrouter.ai/api/v1"
    return None


def _configured_ai_model() -> str:
    provider = _selected_ai_provider()
    if provider == "openai":
        return _first_configured_env("OPENAI_MODEL") or "gpt-4.1-mini"
    if provider == "openrouter":
        return _first_configured_env("OPENROUTER_MODEL") or "openai/gpt-4.1-mini"
    model = _first_configured_env("AI_MODEL", "GROQ_MODEL", "OPENROUTER_MODEL")
    if model:
        return model
    base_url = _configured_ai_base_url() or ""
    if urlsplit(base_url).hostname == "api.groq.com":
        return "openai/gpt-oss-20b"
    return _first_configured_env("OPENAI_MODEL") or "gpt-4.1-mini"


def _env_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS")
    if raw is None:
        raw = "http://localhost:3000,http://127.0.0.1:3000"
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


DEFAULT_JWT_SECRET_KEY = "change-this-development-jwt-secret"
WEAK_JWT_SECRET_VALUES = {
    DEFAULT_JWT_SECRET_KEY,
    "secret",
    "jwt-secret",
    "test-jwt-secret",
    "development-jwt-secret",
    "change-me",
    "changeme",
    "password",
}


class Settings(BaseModel):
    app_name: str = Field(default=os.getenv("APP_NAME", "Confidence"))
    app_version: str = Field(default=os.getenv("APP_VERSION", "0.1.0"))
    environment: str = Field(default_factory=lambda: os.getenv("ENVIRONMENT", "development"))
    debug: bool = Field(default=os.getenv("DEBUG", "false").lower() == "true")
    log_level: str = Field(default=os.getenv("LOG_LEVEL", "INFO"))
    api_v1_prefix: str = Field(default=os.getenv("API_V1_PREFIX", "/api/v1"))
    database_url: str = Field(default=os.getenv("DATABASE_URL", "sqlite:///./chazy.db"))
    colab_relay_enabled: bool = Field(default_factory=lambda: _env_bool("COLAB_RELAY_ENABLED", False))
    colab_relay_token: str | None = Field(default_factory=lambda: os.getenv("COLAB_RELAY_TOKEN"))
    # Keep one provider-neutral contract while accepting provider-specific aliases.
    openai_api_key: str | None = Field(default_factory=_configured_ai_api_key)
    openai_model: str = Field(default_factory=_configured_ai_model)
    ai_base_url: str | None = Field(default_factory=_configured_ai_base_url)
    ai_site_url: str | None = Field(default=os.getenv("AI_SITE_URL") or None)
    ai_app_name: str = Field(default=os.getenv("AI_APP_NAME", "Chazy"))
    play_package_name: str = Field(default_factory=lambda: os.getenv("PLAY_PACKAGE_NAME", ""))
    play_premium_product_id: str = Field(default_factory=lambda: os.getenv("PLAY_PREMIUM_PRODUCT_ID", ""))
    play_account_binding_key: str = Field(default_factory=lambda: os.getenv("PLAY_ACCOUNT_BINDING_KEY", ""))
    play_token_encryption_key: str = Field(default_factory=lambda: os.getenv("PLAY_TOKEN_ENCRYPTION_KEY", ""))
    play_push_audience: str = Field(default_factory=lambda: os.getenv("PLAY_PUSH_AUDIENCE", ""))
    play_push_service_account: str = Field(default_factory=lambda: os.getenv("PLAY_PUSH_SERVICE_ACCOUNT", ""))
    play_allow_test_purchases: bool = Field(default_factory=lambda: _env_bool("PLAY_ALLOW_TEST_PURCHASES", False))
    ai_free_daily_requests: int = Field(default_factory=lambda: _env_int("AI_FREE_DAILY_REQUESTS", 50))
    ai_free_daily_tokens: int = Field(default_factory=lambda: _env_int("AI_FREE_DAILY_TOKENS", 100000))
    ai_free_concurrency: int = Field(default_factory=lambda: _env_int("AI_FREE_CONCURRENCY", 2))
    ai_premium_daily_requests: int = Field(default_factory=lambda: _env_int("AI_PREMIUM_DAILY_REQUESTS", 500))
    ai_premium_daily_tokens: int = Field(default_factory=lambda: _env_int("AI_PREMIUM_DAILY_TOKENS", 1000000))
    ai_premium_concurrency: int = Field(default_factory=lambda: _env_int("AI_PREMIUM_CONCURRENCY", 4))
    openai_timeout_seconds: float = Field(default=_env_float("OPENAI_TIMEOUT_SECONDS", 15.0))
    openai_max_retries: int = Field(default=_env_int("OPENAI_MAX_RETRIES", 1))
    openai_retry_base_delay_seconds: float = Field(default=_env_float("OPENAI_RETRY_BASE_DELAY_SECONDS", 0.5))
    openai_startup_client_check: bool = Field(default_factory=lambda: _env_bool("OPENAI_STARTUP_CLIENT_CHECK", False))
    smtp_host: str | None = Field(default_factory=lambda: os.getenv("SMTP_HOST"))
    smtp_port: int = Field(default_factory=lambda: _env_int("SMTP_PORT", 587))
    smtp_username: str | None = Field(default_factory=lambda: os.getenv("SMTP_USERNAME"))
    smtp_password: str | None = Field(default_factory=lambda: os.getenv("SMTP_PASSWORD"))
    smtp_from_email: str | None = Field(default_factory=lambda: os.getenv("SMTP_FROM_EMAIL"))
    smtp_use_tls: bool = Field(default_factory=lambda: _env_bool("SMTP_USE_TLS", True))
    smtp_use_ssl: bool = Field(default_factory=lambda: _env_bool("SMTP_USE_SSL", False))
    smtp_timeout_seconds: float = Field(default_factory=lambda: _env_float("SMTP_TIMEOUT_SECONDS", 20.0))
    password_reset_base_url: str = Field(default=os.getenv("PASSWORD_RESET_BASE_URL", "https://example.com/reset-password"))
    jwt_secret_key: str = Field(default_factory=lambda: os.getenv("JWT_SECRET_KEY", DEFAULT_JWT_SECRET_KEY))
    jwt_access_token_minutes: int = Field(default=_env_int("JWT_ACCESS_TOKEN_MINUTES", 30))
    jwt_refresh_token_days: int = Field(default=_env_int("JWT_REFRESH_TOKEN_DAYS", 30))
    jwt_issuer: str = Field(default=os.getenv("JWT_ISSUER", "chazy-api"))
    admin_emails: list[str] = Field(
        default_factory=lambda: [
            email.strip().lower()
            for email in os.getenv("ADMIN_EMAILS", "").split(",")
            if email.strip()
        ]
    )
    cors_origins: list[str] = Field(default_factory=_env_cors_origins)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def validate_production_jwt_secret(settings: Settings | None = None) -> None:
    active_settings = settings or get_settings()
    environment = active_settings.environment.strip().lower()
    if environment not in {"production", "prod"}:
        return

    secret = active_settings.jwt_secret_key.strip()
    weak_reasons = []
    if not secret:
        weak_reasons.append("it is empty")
    if secret in WEAK_JWT_SECRET_VALUES:
        weak_reasons.append("it uses a known default or test value")
    if len(secret) < 32:
        weak_reasons.append("it is shorter than 32 characters")
    lowered = secret.lower()
    if any(marker in lowered for marker in ("change-this", "changeme", "development", "default")):
        weak_reasons.append("it contains a placeholder marker")

    if weak_reasons:
        raise RuntimeError(
            "Refusing to start in production because JWT_SECRET_KEY is weak: "
            + "; ".join(dict.fromkeys(weak_reasons))
            + ". Set JWT_SECRET_KEY to a unique high-entropy secret."
        )


def validate_production_debug(settings: Settings | None = None) -> None:
    active_settings = settings or get_settings()
    if active_settings.environment.strip().lower() in {"production", "prod"} and active_settings.debug:
        raise RuntimeError("DEBUG must be false in production.")


def validate_production_database_url(settings: Settings | None = None) -> None:
    active_settings = settings or get_settings()
    if active_settings.environment.strip().lower() not in {"production", "prod"}:
        return

    try:
        database_url = make_url(active_settings.database_url)
    except Exception as exc:
        raise RuntimeError("Production requires DATABASE_URL to be a valid PostgreSQL connection URL.") from exc

    if database_url.get_backend_name() not in {"postgres", "postgresql"}:
        raise RuntimeError("Production requires a durable PostgreSQL DATABASE_URL; SQLite is for local development only.")
    if not database_url.host or not database_url.database:
        raise RuntimeError("Production DATABASE_URL must include a PostgreSQL host and database name.")
    driver = database_url.drivername.partition("+")[2]
    if driver not in {"", "psycopg"}:
        raise RuntimeError("Production PostgreSQL URLs must use the psycopg driver or an unqualified PostgreSQL URL.")


def validate_production_cors_origins(settings: Settings | None = None) -> None:
    active_settings = settings or get_settings()
    if active_settings.environment.strip().lower() not in {"production", "prod"}:
        return

    origins = active_settings.cors_origins
    if not origins or "*" in origins:
        raise RuntimeError("Production requires explicit trusted HTTPS origins in CORS_ORIGINS; wildcard origins are not allowed.")

    for origin in origins:
        parsed = urlsplit(origin)
        if "*" in origin or parsed.username or parsed.password:
            raise RuntimeError("Production CORS_ORIGINS entries must be exact trusted origins without wildcards or user information.")
        if parsed.scheme != "https" or not parsed.netloc or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise RuntimeError("Production CORS_ORIGINS entries must be exact HTTPS origins without paths or query strings.")

