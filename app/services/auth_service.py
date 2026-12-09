from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.split import SplitProfile
from app.models.user import PasswordResetToken, RefreshToken, User
from app.services.ledger_service import LedgerService


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


class AuthService:
    """User registration, authentication, and JWT token lifecycle management."""

    @staticmethod
    async def register_user(
        db: AsyncSession,
        *,
        email: str,
        password: str,
        full_name: str,
        phone_number: str | None = None,
    ) -> tuple[User, dict]:
        normalized_email = email.strip().lower()
        existing = await db.execute(select(User).where(User.email == normalized_email))
        if existing.scalar_one_or_none() is not None:
            raise ConflictError("An account with this email already exists")

        user = User(
            email=normalized_email,
            hashed_password=hash_password(password),
            full_name=full_name.strip(),
            phone_number=phone_number,
        )
        db.add(user)
        await db.flush()

        # Provision user's main wallet and default split profile
        await LedgerService.ensure_system_accounts(db)
        await LedgerService.get_or_create_user_main_wallet(db, user.id)
        db.add(SplitProfile(user_id=user.id))
        await db.flush()

        tokens = await AuthService._issue_token_pair(db, user)
        await db.commit()
        await db.refresh(user)
        return user, tokens

    @staticmethod
    async def login_user(db: AsyncSession, *, email: str, password: str) -> tuple[User, dict]:
        normalized_email = email.strip().lower()
        res = await db.execute(select(User).where(User.email == normalized_email))
        user = res.scalar_one_or_none()
        if user is None or not verify_password(password, user.hashed_password):
            raise AuthenticationError("Invalid email or password")
        if not user.is_active:
            raise AuthenticationError("User account is disabled")

        tokens = await AuthService._issue_token_pair(db, user)
        await db.commit()
        return user, tokens

    @staticmethod
    async def refresh_tokens(db: AsyncSession, refresh_token_str: str) -> dict:
        try:
            payload = decode_token(refresh_token_str)
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid or expired refresh token") from exc

        if payload.get("type") != "refresh":
            raise AuthenticationError("Invalid token type")

        jti = payload.get("jti")
        user_id = payload.get("sub")
        if not jti or not user_id:
            raise AuthenticationError("Malformed refresh token")

        token_res = await db.execute(select(RefreshToken).where(RefreshToken.token_jti == jti))
        stored = token_res.scalar_one_or_none()
        if stored is None or stored.revoked or _ensure_utc(stored.expires_at) <= datetime.now(timezone.utc):
            raise AuthenticationError("Refresh token has been revoked or expired")

        user_res = await db.execute(select(User).where(User.id == user_id))
        user = user_res.scalar_one_or_none()
        if user is None or not user.is_active:
            raise AuthenticationError("User not found or inactive")

        stored.revoked = True
        tokens = await AuthService._issue_token_pair(db, user)
        await db.commit()
        return tokens

    @staticmethod
    async def revoke_refresh_token(db: AsyncSession, refresh_token_str: str) -> None:
        try:
            payload = decode_token(refresh_token_str)
        except jwt.PyJWTError:
            return
        jti = payload.get("jti")
        if not jti:
            return
        res = await db.execute(select(RefreshToken).where(RefreshToken.token_jti == jti))
        stored = res.scalar_one_or_none()
        if stored is not None:
            stored.revoked = True
            await db.commit()


    @staticmethod
    async def create_password_reset_token(db: AsyncSession, email: str) -> str | None:
        """Create a short-lived, single-use reset token; store only its SHA-256 hash."""
        normalized_email = email.strip().lower()
        result = await db.execute(select(User).where(User.email == normalized_email))
        user = result.scalar_one_or_none()
        if user is None or not user.is_active:
            return None

        now = datetime.now(timezone.utc)
        # Invalidate any earlier unused reset tokens for this account.
        existing = await db.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
            )
        )
        for old_token in existing.scalars().all():
            old_token.used_at = now

        raw_token = secrets.token_urlsafe(48)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        settings = get_settings()
        db.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=now + timedelta(minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES),
            )
        )
        await db.commit()
        return raw_token

    @staticmethod
    async def reset_password(db: AsyncSession, token: str, new_password: str) -> None:
        """Consume a valid reset token, change password, and revoke refresh sessions."""
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        result = await db.execute(
            select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
        )
        reset_record = result.scalar_one_or_none()
        now = datetime.now(timezone.utc)
        if (
            reset_record is None
            or reset_record.used_at is not None
            or _ensure_utc(reset_record.expires_at) <= now
        ):
            raise AuthenticationError("Invalid or expired password reset token")

        user_result = await db.execute(select(User).where(User.id == reset_record.user_id))
        user = user_result.scalar_one_or_none()
        if user is None or not user.is_active:
            raise AuthenticationError("Invalid or expired password reset token")

        user.hashed_password = hash_password(new_password)
        reset_record.used_at = now

        # Revoke every existing refresh session after a password change.
        refresh_result = await db.execute(
            select(RefreshToken).where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked.is_(False),
            )
        )
        for refresh_record in refresh_result.scalars().all():
            refresh_record.revoked = True

        await db.commit()

    @staticmethod
    async def _issue_token_pair(db: AsyncSession, user: User) -> dict:
        settings = get_settings()
        access_token, _, _ = create_access_token(
            subject=user.id,
            extra_claims={"email": user.email, "kyc_status": user.kyc_status.value},
        )
        refresh_token, refresh_jti, refresh_exp = create_refresh_token(subject=user.id)
        db.add(
            RefreshToken(
                user_id=user.id,
                token_jti=refresh_jti,
                expires_at=refresh_exp,
            )
        )
        await db.flush()
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in_seconds": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        }
