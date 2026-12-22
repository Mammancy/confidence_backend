"""Google Play subscription verification. Never log purchase tokens."""
import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.models.play_subscription import PlaySubscription
from app.models.user import User
from app.services.entitlement_service import as_utc

ACCESS_STATES = frozenset({
    "SUBSCRIPTION_STATE_ACTIVE", "SUBSCRIPTION_STATE_IN_GRACE_PERIOD", "SUBSCRIPTION_STATE_CANCELED",
})


class PlayUnavailable(RuntimeError):
    pass


class PlayInvalid(ValueError):
    pass


class PlayGone(PlayInvalid):
    pass


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def account_id(nonce: str) -> str:
    key = get_settings().play_account_binding_key
    if len(key) < 32 or not nonce:
        raise PlayUnavailable("Google Play is not configured.")
    return hmac.new(key.encode(), f"play-account-v1:{nonce}".encode(), hashlib.sha256).hexdigest()


def get_or_create_account_id(db: Session, user_id: int) -> str:
    locked = db.execute(text("UPDATE users SET id = id WHERE id = :id AND is_active = true"), {"id": user_id})
    if locked.rowcount != 1:
        db.rollback()
        raise PlayInvalid("Active account required.")
    user = db.get(User, user_id, populate_existing=True)
    if not user.play_account_nonce:
        user.play_account_nonce = str(uuid4())
    result = account_id(user.play_account_nonce)
    db.commit()
    return result


def configured() -> bool:
    s = get_settings()
    return bool(s.play_package_name and s.play_premium_product_id and
                len(s.play_account_binding_key) >= 32 and s.play_token_encryption_key)


class TokenCipher:
    def __init__(self):
        try:
            from cryptography.fernet import Fernet
            self.cipher = Fernet(get_settings().play_token_encryption_key.encode())
        except Exception as exc:
            raise PlayUnavailable("Google Play token storage is unavailable.") from exc

    def encrypt(self, token: str) -> str:
        return self.cipher.encrypt(token.encode()).decode()

    def decrypt(self, value: str) -> str:
        try:
            return self.cipher.decrypt(value.encode()).decode()
        except Exception as exc:
            raise PlayUnavailable("Google Play token storage is unavailable.") from exc


class PlayGateway:
    """Authenticated Android Publisher API adapter using application default credentials."""
    def __init__(self):
        try:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
            credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/androidpublisher"])
            self.session = AuthorizedSession(credentials)
        except Exception as exc:
            raise PlayUnavailable("Google Play credentials are unavailable.") from exc

    def _url(self, suffix: str) -> str:
        package = quote(get_settings().play_package_name, safe="")
        return f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{package}/{suffix}"

    def get(self, token: str) -> dict:
        try:
            response = self.session.get(self._url("purchases/subscriptionsv2/tokens/" + quote(token, safe="")),
                                        timeout=20)
            if response.status_code == 410:
                raise PlayGone("Purchase is no longer available.")
            if response.status_code in (400, 404):
                raise PlayInvalid("Purchase could not be verified.")
            if not response.ok:
                raise PlayUnavailable("Google Play verification is unavailable.")
            return response.json()
        except (PlayInvalid, PlayUnavailable):
            raise
        except Exception as exc:
            raise PlayUnavailable("Google Play verification is unavailable.") from exc

    def acknowledge(self, product: str, token: str) -> None:
        suffix = ("purchases/subscriptions/" + quote(product, safe="") +
                  "/tokens/" + quote(token, safe="") + ":acknowledge")
        try:
            response = self.session.post(self._url(suffix), json={}, timeout=20)
            if not response.ok:
                raise PlayUnavailable("Google Play acknowledgement is unavailable.")
        except PlayUnavailable:
            raise
        except Exception as exc:
            raise PlayUnavailable("Google Play acknowledgement is unavailable.") from exc

    def close(self):
        self.session.close()


class PlayBillingService:
    def __init__(self, db: Session, gateway=None, cipher=None):
        if not configured():
            raise PlayUnavailable("Google Play is not configured.")
        self.db = db
        self.cipher = cipher or TokenCipher()
        self.gateway = gateway or PlayGateway()

    def verify(self, user_id: int, token: str) -> PlaySubscription:
        if not token or len(token) > 4096 or any(ord(c) < 33 for c in token):
            raise PlayInvalid("Invalid purchase token.")
        started = datetime.now(timezone.utc)
        try:
            purchase = self.gateway.get(token)
        except PlayGone:
            # A previously verified token can be retired once Google reports it gone.
            record = self.db.get(PlaySubscription, token_hash(token), populate_existing=True)
            if record is None or record.user_id != user_id:
                raise PlayInvalid("Purchase could not be verified.")
            locked = self.db.execute(text("UPDATE users SET id = id WHERE id = :id AND is_active = true"),
                                     {"id": user_id})
            if locked.rowcount != 1:
                self.db.rollback()
                raise PlayInvalid("Active account required.")
            record = self.db.get(PlaySubscription, token_hash(token), populate_existing=True)
            if record is None or record.user_id != user_id:
                self.db.rollback()
                raise PlayInvalid("Purchase could not be verified.")
            if as_utc(record.verified_at) <= started:
                record.state = "SUBSCRIPTION_STATE_EXPIRED"
                record.verified_at = started
            self.db.commit()
            return record
        settings = get_settings()
        if not isinstance(purchase, dict):
            raise PlayInvalid("Invalid purchase response.")
        if "testPurchase" in purchase and not settings.play_allow_test_purchases:
            raise PlayInvalid("Test purchases are disabled.")
        external = purchase.get("externalAccountIdentifiers") or {}
        binding = external.get("obfuscatedExternalAccountId")
        user = self.db.get(User, user_id, populate_existing=True)
        if (user is None or not user.play_account_nonce or not isinstance(binding, str)
                or not hmac.compare_digest(binding, account_id(user.play_account_nonce))):
            raise PlayInvalid("Purchase does not belong to this account.")
        product = settings.play_premium_product_id
        items = [item for item in purchase.get("lineItems", [])
                 if isinstance(item, dict) and item.get("productId") == product]
        if not items:
            raise PlayInvalid("Purchase product is not recognized.")
        expiries = []
        for item in items:
            value = item.get("expiryTime")
            if value:
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        raise ValueError()
                    expiries.append(as_utc(parsed))
                except (TypeError, ValueError, AttributeError) as exc:
                    raise PlayInvalid("Invalid purchase expiry.") from exc
        expiry = max(expiries) if expiries else None
        state = purchase.get("subscriptionState")
        if not isinstance(state, str) or len(state) > 80:
            raise PlayInvalid("Invalid purchase state.")
        ack = purchase.get("acknowledgementState") == "ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED"
        digest = token_hash(token)
        linked = purchase.get("linkedPurchaseToken")
        try:
            locked = self.db.execute(text("UPDATE users SET id = id WHERE id = :id AND is_active = true"),
                                     {"id": user_id})
            if locked.rowcount != 1:
                raise PlayInvalid("Active account required.")
            record = self.db.get(PlaySubscription, digest, populate_existing=True)
            if record is not None and record.user_id != user_id:
                raise PlayInvalid("Purchase does not belong to this account.")
            old = self.db.get(PlaySubscription, token_hash(linked)) if isinstance(linked, str) and linked else None
            if old is not None and old.user_id != user_id:
                raise PlayInvalid("Linked purchase does not belong to this account.")
            if record is None:
                record = PlaySubscription(token_hash=digest, user_id=user_id,
                    encrypted_token=self.cipher.encrypt(token), product_id=product, state=state,
                    expires_at=expiry, acknowledged=ack, superseded=False, verified_at=started)
                self.db.add(record)
            elif as_utc(record.verified_at) <= started:
                record.state = state
                record.expires_at = expiry
                record.acknowledged = ack
                record.verified_at = started
            if (old is not None and not record.superseded and old.token_hash != digest
                    and state in ACCESS_STATES and expiry and expiry > started):
                old.superseded = True
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise PlayInvalid("Purchase could not be associated with this account.") from exc
        except Exception:
            self.db.rollback()
            raise

        # Persist verified access before acknowledging. A failed acknowledgement is retried
        # on the next verification or reconciliation run.
        if (not record.superseded and record.state in ACCESS_STATES and record.expires_at
                and as_utc(record.expires_at) > datetime.now(timezone.utc) and not record.acknowledged):
            self.gateway.acknowledge(product, token)
            record.acknowledged = True
            self.db.commit()
        return record

    def close(self):
        close = getattr(self.gateway, "close", None)
        if close:
            close()
