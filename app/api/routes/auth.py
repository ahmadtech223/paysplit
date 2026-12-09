from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import limiter
from app.models.user import User
from app.schemas.auth import (
    AuthResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    ResetPasswordResponse,
    TokenResponse,
    UserResponse,
)
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])
settings = get_settings()


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new PaySplit user",
)
@limiter.limit(settings.RATE_LIMIT_AUTH)
async def register(
    request: Request,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    user, tokens = await AuthService.register_user(
        db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        phone_number=payload.phone_number,
    )
    return AuthResponse(user=UserResponse.model_validate(user), tokens=TokenResponse(**tokens))


@router.post(
    "/login",
    response_model=AuthResponse,
    summary="Authenticate user and issue JWT access + refresh tokens",
)
@limiter.limit(settings.RATE_LIMIT_AUTH)
async def login(
    request: Request,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    user, tokens = await AuthService.login_user(
        db,
        email=payload.email,
        password=payload.password,
    )
    return AuthResponse(user=UserResponse.model_validate(user), tokens=TokenResponse(**tokens))



@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    summary="Request a password reset token",
)
@limiter.limit(settings.RATE_LIMIT_AUTH)
async def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> ForgotPasswordResponse:
    token = await AuthService.create_password_reset_token(db, str(payload.email))
    # Returning the token is permitted only for local development/testing.
    expose_token = (
        settings.EXPOSE_PASSWORD_RESET_TOKEN
        and settings.APP_ENV.lower() not in {"production", "prod"}
    )
    return ForgotPasswordResponse(
        message="If an active account exists for this email, a password reset token has been created.",
        reset_token=token if expose_token else None,
        expires_in_seconds=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    summary="Set a new password using a one-time reset token",
)
@limiter.limit(settings.RATE_LIMIT_AUTH)
async def reset_password(
    payload: ResetPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> ResetPasswordResponse:
    await AuthService.reset_password(db, payload.token, payload.new_password)
    return ResetPasswordResponse(message="Password has been reset successfully. Please log in again.")

@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rotate refresh token and issue a fresh token pair",
)
async def refresh(
    payload: RefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    tokens = await AuthService.refresh_tokens(db, payload.refresh_token)
    return TokenResponse(**tokens)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a refresh token",
)
async def logout(
    payload: LogoutRequest,
    db: AsyncSession = Depends(get_db),
) -> None:
    await AuthService.revoke_refresh_token(db, payload.refresh_token)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current authenticated user profile",
)
async def me(current_user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(current_user)
