from datetime import datetime
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from app.models.enums import KYCIdType, KYCStatus


class RegisterRequest(BaseModel):
    email: EmailStr = Field(..., examples=["ada.okafor@example.com"])
    password: str = Field(..., min_length=8, max_length=128, examples=["StrongPass123!"])
    full_name: str = Field(..., min_length=2, max_length=255, examples=["Ada Okafor"])
    phone_number: str | None = Field(default=None, max_length=32, examples=["+2348012345678"])


class LoginRequest(BaseModel):
    email: EmailStr = Field(..., examples=["ada.okafor@example.com"])
    password: str = Field(..., examples=["StrongPass123!"])


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: EmailStr
    full_name: str
    phone_number: str | None
    kyc_status: KYCStatus
    kyc_id_type: KYCIdType | None
    kyc_id_number_masked: str | None
    kyc_verified_at: datetime | None
    is_active: bool
    created_at: datetime


class AuthResponse(BaseModel):
    user: UserResponse
    tokens: TokenResponse
