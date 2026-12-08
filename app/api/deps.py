from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, AuthorizationError
from app.core.security import decode_token
from app.models.enums import KYCStatus
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Authenticate the caller via JWT Bearer access token."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Missing bearer authentication token")

    try:
        payload = decode_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid or expired access token") from exc

    if payload.get("type") != "access":
        raise AuthenticationError("Invalid token type; access token required")

    user_id = payload.get("sub")
    if not user_id:
        raise AuthenticationError("Malformed access token")

    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise AuthenticationError("User not found or inactive")
    return user


async def get_verified_user(current_user: User = Depends(get_current_user)) -> User:
    """Ensure the authenticated user has completed KYC verification."""
    if current_user.kyc_status != KYCStatus.VERIFIED:
        raise AuthorizationError("KYC verification required for this operation")
    return current_user
