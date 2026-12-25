from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.models.user import User
from app.schemas.user import ForgotPasswordRequest, ProfileUpdateRequest, ResetPasswordRequest, SignInRequest, SignUpRequest
from app.services.email_service import EmailConfigurationError, EmailDeliveryError, EmailService
from app.services.refresh_token_service import RefreshTokenService

logger = logging.getLogger(__name__)


class AuthService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()

    def sign_up(self, payload: SignUpRequest) -> User:
        email = payload.email.lower().strip()
        return self.create_user(payload, role="user")

    def create_user(self, payload: SignUpRequest, *, role: str = "user") -> User:
        email = payload.email.lower().strip()
        existing = self.db.scalar(select(User).where(User.email == email).limit(1))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )

        user = User(
            external_id=f"email:{email}",
            email=email,
            full_name=payload.full_name.strip(),
            phone_number=payload.phone_number.strip(),
            country=payload.country.strip(),
            state=payload.state.strip(),
            password_hash=self._hash_password(payload.password),
            timezone="Africa/Lagos",
            role=role,
            is_active=True,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def admin_exists(self) -> bool:
        return self.db.scalar(select(User.id).where(User.role == "admin").limit(1)) is not None

    def create_first_admin(self, payload: SignUpRequest) -> User:
        if self.admin_exists():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin setup is already complete.",
            )
        return self.create_user(payload, role="admin")

    def sign_in(self, payload: SignInRequest) -> User:
        email = payload.email.lower().strip()
        user = self.db.scalar(select(User).where(User.email == email).limit(1))
        if user is None or not user.password_hash or not self._verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This account is disabled.",
            )
        return user

    def get_profile(self, user_id: int) -> User:
        user = self.db.get(User, user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found.")
        return user

    def update_response_length_preference(self, user_id: int, preference: str) -> User:
        user = self.get_profile(user_id)
        normalized = preference.upper()
        if normalized not in {"SHORT", "MEDIUM", "DETAILED"}:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid response length preference.")
        user.response_length_preference = normalized
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def update_profile(self, user_id: int, payload: ProfileUpdateRequest) -> User:
        user = self.get_profile(user_id)
        if payload.full_name is not None:
            user.full_name = payload.full_name.strip()
        if payload.bio is not None:
            user.bio = payload.bio.strip()
        if payload.learning_goal is not None:
            user.learning_goal = payload.learning_goal.strip()
        if payload.response_length_preference is not None:
            normalized = payload.response_length_preference.upper()
            if normalized not in {"SHORT", "MEDIUM", "DETAILED"}:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid response length preference.")
            user.response_length_preference = normalized
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def delete_account(self, user_id: int, password: str) -> int:
        user = self.get_profile(user_id)
        if not user.password_hash or not self._verify_password(password, user.password_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect password.")
        from app.services.privacy_service import PrivacyDeletionError, erase_account
        try:
            return erase_account(self.db, user_id)
        except PrivacyDeletionError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def forgot_password(self, payload: ForgotPasswordRequest) -> None:
        email = payload.email.lower().strip()
        user = self.db.scalar(select(User).where(User.email == email).limit(1))
        if user is None:
            logger.info("password_reset requested for unknown email")
            return

        reset_token = secrets.token_urlsafe(32)
        user.password_reset_token_hash = self._hash_reset_token(reset_token)
        user.password_reset_expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
        self.db.add(user)
        self.db.commit()

        reset_link = self._build_reset_link(reset_token)
        email_service = EmailService()
        try:
            email_service.send_password_reset_email(
                recipient=email,
                reset_link=reset_link,
                reset_code=reset_token,
            )
        except EmailConfigurationError as exc:
            logger.error("password_reset email configuration error user_id=%s error=%s", user.id, exc)
        except EmailDeliveryError:
            logger.exception("password_reset email delivery failed user_id=%s", user.id)

    def reset_password(self, payload: ResetPasswordRequest) -> None:
        token_hash = self._hash_reset_token(payload.token)
        user = self.db.scalar(select(User).where(User.password_reset_token_hash == token_hash).limit(1))
        if user is None or user.password_reset_expires_at is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset token.")

        expires_at = user.password_reset_expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset token.")

        user.password_hash = self._hash_password(payload.new_password)
        user.password_reset_token_hash = None
        user.password_reset_expires_at = None
        self.db.add(user)
        RefreshTokenService(self.db).revoke_all_for_user(user.id, commit=False)
        self.db.commit()

        if user.email:
            try:
                EmailService().send_password_reset_success_email(recipient=user.email)
            except EmailConfigurationError as exc:
                logger.error("password_reset_success email configuration error user_id=%s error=%s", user.id, exc)
            except EmailDeliveryError:
                logger.exception("password_reset_success email delivery failed user_id=%s", user.id)

    def change_password(self, *, user_id: int, current_password: str, new_password: str) -> None:
        user = self.get_profile(user_id)
        if not user.password_hash or not self._verify_password(current_password, user.password_hash):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")

        user.password_hash = self._hash_password(new_password)
        self.db.add(user)
        RefreshTokenService(self.db).revoke_all_for_user(user.id, commit=False)
        self.db.commit()

    def _build_reset_link(self, token: str) -> str:
        separator = "&" if "?" in self.settings.password_reset_base_url else "?"
        return f"{self.settings.password_reset_base_url}{separator}{urlencode({'token': token})}"

    @staticmethod
    def _hash_password(password: str) -> str:
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
        return "pbkdf2_sha256$120000$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(digest).decode("ascii")

    @staticmethod
    def _verify_password(password: str, stored_hash: str) -> bool:
        try:
            algorithm, iterations_raw, salt_raw, digest_raw = stored_hash.split("$", 3)
            if algorithm != "pbkdf2_sha256":
                return False
            iterations = int(iterations_raw)
            salt = base64.b64decode(salt_raw.encode("ascii"))
            expected = base64.b64decode(digest_raw.encode("ascii"))
        except (ValueError, TypeError):
            return False

        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)

    @staticmethod
    def _hash_reset_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

