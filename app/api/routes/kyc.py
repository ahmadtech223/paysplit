from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.kyc import KYCVerifyRequest, KYCVerifyResponse, VirtualAccountResponse
from app.services.kyc_service import KYCService

router = APIRouter(prefix="/kyc", tags=["KYC & Virtual Accounts"])


@router.post(
    "/verify",
    response_model=KYCVerifyResponse,
    summary="Submit KYC identity details and provision a dedicated salary virtual account",
)
async def verify_kyc(
    payload: KYCVerifyRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> KYCVerifyResponse:
    user, va = await KYCService.verify_kyc(
        db,
        user=current_user,
        id_type=payload.id_type,
        id_number=payload.id_number,
        date_of_birth=payload.date_of_birth,
    )
    return KYCVerifyResponse(
        user_id=user.id,
        kyc_status=user.kyc_status,
        kyc_id_type=user.kyc_id_type,
        kyc_id_number_masked=user.kyc_id_number_masked or "",
        kyc_verified_at=user.kyc_verified_at,
        virtual_account=VirtualAccountResponse.model_validate(va),
    )


@router.get(
    "/virtual-account",
    response_model=VirtualAccountResponse,
    summary="Retrieve the authenticated user's dedicated salary virtual account",
)
async def get_virtual_account(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VirtualAccountResponse:
    va = await KYCService.get_virtual_account(db, current_user.id)
    return VirtualAccountResponse.model_validate(va)
