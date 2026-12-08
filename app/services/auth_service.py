from datetime import datetime, timezone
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
from app.models.user import RefreshToken, User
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
