from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.models.enums import KYCIdType, KYCStatus


class KYCVerifyRequest(BaseModel):
    id_type: KYCIdType = Field(..., examples=[KYCIdType.BVN])
    id_number: str = Field(..., min_length=8, max_length=20, examples=["22334455667"])
    date_of_birth: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", examples=["1994-05-14"])

    @field_validator("id_number")
    @classmethod
    def validate_id_number(cls, v: str, info) -> str:
        cleaned = v.strip()
        id_type = info.data.get("id_type")
        if id_type in (KYCIdType.BVN, KYCIdType.NIN):
            if not (cleaned.isdigit() and len(cleaned) == 11):
                raise ValueError(f"{id_type.value} must be exactly 11 digits")
        return cleaned


class VirtualAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    account_number: str
    bank_name: str
    bank_code: str
    account_name: str
    provider: str
    provider_reference: str
    currency: str
    is_active: bool
    created_at: datetime


class KYCVerifyResponse(BaseModel):
    user_id: str
    kyc_status: KYCStatus
    kyc_id_type: KYCIdType
    kyc_id_number_masked: str
    kyc_verified_at: datetime
    virtual_account: VirtualAccountResponse
