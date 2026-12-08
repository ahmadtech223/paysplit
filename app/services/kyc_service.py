from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.exceptions import NotFoundError, ValidationDomainError
from app.models.enums import KYCIdType, KYCStatus
from app.models.user import User, VirtualAccount
from app.services.payment_gateway import PaymentGatewayAdapter, get_payment_gateway


def _mask_id_number(raw: str) -> str:
    if len(raw) <= 4:
        return "*" * len(raw)
    return ("*" * (len(raw) - 4)) + raw[-4:]


class KYCService:
    """Handles identity verification and dedicated virtual account provisioning."""

    @staticmethod
    async def verify_kyc(
        db: AsyncSession,
        *,
        user: User,
        id_type: KYCIdType,
        id_number: str,
        date_of_birth: str,
        gateway: PaymentGatewayAdapter | None = None,
    ) -> tuple[User, VirtualAccount]:
        cleaned_id = id_number.strip()
        if len(set(cleaned_id)) == 1:
            raise ValidationDomainError("Identity verification failed: invalid ID number provided")

        # Validate realistic DOB
        try:
            dob = datetime.strptime(date_of_birth, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValidationDomainError("Invalid date_of_birth format; expected YYYY-MM-DD") from exc

        if dob.year < 1920 or (datetime.now(timezone.utc).date().year - dob.year) < 18:
            raise ValidationDomainError("User must be at least 18 years old to pass KYC")

        user.kyc_status = KYCStatus.VERIFIED
        user.kyc_id_type = id_type
        user.kyc_id_number_masked = _mask_id_number(cleaned_id)
        user.kyc_verified_at = datetime.now(timezone.utc)

        va_res = await db.execute(select(VirtualAccount).where(VirtualAccount.user_id == user.id))
        va = va_res.scalar_one_or_none()
        if va is None:
            adapter = gateway or get_payment_gateway()
            va_data = await adapter.create_virtual_account(
                user_id=user.id,
                full_name=user.full_name,
                email=user.email,
            )
            va = VirtualAccount(
                user_id=user.id,
                account_number=va_data.account_number,
                bank_name=va_data.bank_name,
                bank_code=va_data.bank_code,
                account_name=va_data.account_name,
                provider=va_data.provider,
                provider_reference=va_data.provider_reference,
                currency=va_data.currency,
            )
            db.add(va)

        await db.commit()
        await db.refresh(user)
        await db.refresh(va)
        return user, va

    @staticmethod
    async def get_virtual_account(db: AsyncSession, user_id: str) -> VirtualAccount:
        res = await db.execute(select(VirtualAccount).where(VirtualAccount.user_id == user_id))
        va = res.scalar_one_or_none()
        if va is None:
            raise NotFoundError(
                "Virtual account not provisioned yet. Complete KYC verification first."
            )
        return va
