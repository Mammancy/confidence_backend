"""Check release configuration locally. This command makes no network requests."""
import argparse
import base64
import importlib.util
from urllib.parse import urlsplit

from app.config.settings import (get_settings, validate_production_cors_origins,
                                 validate_production_database_url, validate_production_debug,
                                 validate_production_jwt_secret)


def check_settings(settings, email_health, *, require_ai=False, require_email=False, require_billing=False):
    failures, warnings = [], []
    if settings.environment.strip().lower() not in {"production", "prod"}:
        failures.append("Set ENVIRONMENT=production for the hosted release.")
    production = settings.model_copy(update={"environment": "production"})
    for label, validator in (
        ("Production database URL", validate_production_database_url),
        ("JWT secret", validate_production_jwt_secret),
        ("Trusted HTTPS origins", validate_production_cors_origins),
        ("Debug mode", validate_production_debug),
    ):
        try:
            validator(production)
        except (RuntimeError, ValueError):
            failures.append(label + " is invalid.")
    if settings.colab_relay_enabled:
        failures.append("Disable the development Colab relay.")
    if settings.openai_api_key:
        endpoint = urlsplit(settings.ai_base_url or "https://api.openai.com/v1")
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.password:
            failures.append("The AI endpoint must use HTTPS without embedded credentials.")
    else:
        (failures if require_ai else warnings).append("No selected AI key is configured; chat uses the built-in coach.")
    if not email_health["configured"]:
        (failures if require_email else warnings).append("Password-reset email is not configured.")
    try:
        encoded = settings.play_token_encryption_key.encode("ascii")
        decoded = base64.b64decode(encoded, altchars=b"-_", validate=True)
        valid_cipher = len(decoded) == 32 and base64.urlsafe_b64encode(decoded) == encoded
    except (ValueError, TypeError, UnicodeError):
        valid_cipher = False
    billing = bool(settings.play_package_name and settings.play_premium_product_id
                   and len(settings.play_account_binding_key) >= 32 and valid_cipher
                   and settings.play_push_service_account and settings.play_push_audience
                   and urlsplit(settings.play_push_audience).scheme == "https")
    if not billing:
        (failures if require_billing else warnings).append("Play billing or notification configuration is incomplete.")
    if settings.play_allow_test_purchases:
        warnings.append("Play test purchases are enabled; verify this is restricted to staging.")
    return failures, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ai", action="store_true")
    parser.add_argument("--require-email", action="store_true")
    parser.add_argument("--require-billing", action="store_true")
    parser.add_argument("--require-audio-storage", action="store_true")
    args = parser.parse_args()
    try:
        from app.services.email_service import EmailService
        failures, warnings = check_settings(get_settings(), EmailService().health_check(),
                                            require_ai=args.require_ai, require_email=args.require_email,
                                            require_billing=args.require_billing)
        from app.services.audio_storage import upload_storage_ready
        if not upload_storage_ready("production"):
            (failures if args.require_audio_storage else warnings).append(
                "Durable private audio storage is not configured; server audio uploads are disabled.")
        for module in ("fastapi", "uvicorn", "sqlalchemy", "psycopg", "openai", "cryptography", "google.auth"):
            try:
                available = importlib.util.find_spec(module) is not None
            except (ImportError, ValueError):
                available = False
            if not available:
                required = module not in {"cryptography", "google.auth"} or args.require_billing
                (failures if required else warnings).append("Runtime dependency unavailable: " + module)
    except Exception as exc:
        print("Configuration could not be loaded (" + type(exc).__name__ + ").")
        return 1
    for message in failures:
        print("FAIL:", message)
    for message in warnings:
        print("WARN:", message)
    print("Configuration checks " + ("failed." if failures else "passed.") +
          " Live services and database connectivity were not checked.")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
