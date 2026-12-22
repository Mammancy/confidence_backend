"""Authenticated Pub/Sub push handling for Google Play notifications."""
import base64
import json

from app.config.settings import get_settings
from app.services.play_billing_service import PlayBillingService, PlayInvalid, PlayUnavailable, token_hash
from app.models.play_subscription import PlaySubscription


def verify_push_identity(bearer: str) -> None:
    settings = get_settings()
    if not settings.play_push_audience or not settings.play_push_service_account:
        raise PlayUnavailable("Play notifications are not configured.")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.id_token import verify_oauth2_token
        claims = verify_oauth2_token(bearer, Request(), audience=settings.play_push_audience)
    except Exception as exc:
        raise PlayInvalid("Invalid notification identity.") from exc
    if claims.get("email") != settings.play_push_service_account or claims.get("email_verified") is not True:
        raise PlayInvalid("Invalid notification identity.")


def handle_notification(db, envelope: dict) -> None:
    try:
        encoded = envelope["message"]["data"]
        if not isinstance(encoded, str) or len(encoded) > 65536:
            raise ValueError()
        data = json.loads(base64.b64decode(encoded, validate=True))
        if not isinstance(data, dict) or data.get("packageName") != get_settings().play_package_name:
            raise ValueError()
        notification = data.get("subscriptionNotification") or data.get("voidedPurchaseNotification")
        if not notification:
            return
        token = notification.get("purchaseToken")
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise PlayInvalid("Invalid notification.") from exc
    record = db.get(PlaySubscription, token_hash(token))
    if record is None:
        # A new purchase must first be associated with an authenticated account.
        return
    service = PlayBillingService(db)
    try:
        service.verify(record.user_id, token)
    finally:
        service.close()
