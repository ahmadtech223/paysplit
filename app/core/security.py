from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import uuid
import bcrypt
import jwt
from slowapi import Limiter
from slowapi.util import get_remote_address
from app.core.config import get_settings

limiter = Limiter(key_func=get_remote_address)


def hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except ValueError:
        return False


def create_access_token(subject: str, extra_claims: dict | None = None) -> tuple[str, str, datetime]:
    """Create a signed JWT access token. Returns (token, jti, expires_at)."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    jti = str(uuid.uuid4())
    payload = {
        "sub": subject,
        "type": "access",
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    if extra_claims:
        payload.update(extra_claims)
    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, expires_at


def create_refresh_token(subject: str) -> tuple[str, str, datetime]:
    """Create a signed JWT refresh token. Returns (token, jti, expires_at)."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    jti = str(uuid.uuid4())
    payload = {
        "sub": subject,
        "type": "refresh",
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, expires_at


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token."""
    settings = get_settings()
    return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])


def compute_hmac_signature(payload_bytes: bytes, secret: str, algorithm: str = "sha512") -> str:
    """Compute hex-encoded HMAC signature for webhook payloads."""
    digest_mod = hashlib.sha512 if algorithm == "sha512" else hashlib.sha256
    return hmac.new(secret.encode("utf-8"), payload_bytes, digest_mod).hexdigest()


def verify_hmac_signature(
    payload_bytes: bytes,
    provided_signature: str | None,
    secret: str,
    algorithm: str = "sha512",
) -> bool:
    """Verify webhook HMAC signature using constant-time comparison."""
    if not provided_signature or not secret:
        return False
    expected = compute_hmac_signature(payload_bytes, secret, algorithm=algorithm)
    return hmac.compare_digest(expected.lower(), provided_signature.strip().lower())
