"""Idempotent database seed script for PaySplit demo and local testing."""
import asyncio
from decimal import Decimal
from sqlalchemy import select
from app.core.database import AsyncSessionLocal, Base, engine
from app.models.enums import (
    DestinationType,
    KYCIdType,
    PayCycleFrequency,
    RuleType,
)
from app.models.user import User
from app.services.auth_service import AuthService
from app.services.kyc_service import KYCService
from app.services.ledger_service import LedgerService
from app.services.pay_cycle_service import PayCycleService
from app.services.split_service import SplitService


SEED_EMAIL = "ada.okafor@paysplit.dev"
SEED_PASSWORD = "PaySplitDemo123!"


async def seed() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as db:
        await LedgerService.ensure_system_accounts(db)
        existing = await db.execute(select(User).where(User.email == SEED_EMAIL))
        user = existing.scalar_one_or_none()
        if user is not None:
            print(f"Seed user already exists: {user.email} (id={user.id})")
            return

        user, _tokens = await AuthService.register_user(
            db,
            email=SEED_EMAIL,
            password=SEED_PASSWORD,
            full_name="Ada Okafor",
            phone_number="+2348091112233",
        )
        user, va = await KYCService.verify_kyc(
            db,
            user=user,
            id_type=KYCIdType.BVN,
            id_number="22334455667",
            date_of_birth="1994-05-14",
        )

        emergency_vault = await LedgerService.create_savings_vault(
            db,
            user_id=user.id,
            name="Emergency Fund",
            is_locked=False,
            vault_goal_minor=120_000_000,  # 1,200,000 NGN
        )
        house_vault = await LedgerService.create_savings_vault(
            db,
            user_id=user.id,
            name="House Savings",
            is_locked=True,
            vault_goal_minor=500_000_000,  # 5,000,000 NGN
        )
        await db.commit()

        await SplitService.create_rule(
            db,
            user,
            {
                "name": "Emergency Fund (10%)",
                "rule_type": RuleType.PERCENTAGE,
                "destination_type": DestinationType.SAVINGS_VAULT,
                "percentage": Decimal("10.00"),
                "priority": 1,
                "is_active": True,
                "vault_account_id": emergency_vault.id,
            },
        )
        await SplitService.create_rule(
            db,
            user,
            {
                "name": "Mother Monthly Allowance",
                "rule_type": RuleType.FIXED,
                "destination_type": DestinationType.EXTERNAL_BANK,
                "fixed_amount_minor": 10_000_000,  # 100,000 NGN
                "priority": 2,
                "is_active": True,
                "bank_code": "058",
                "account_number": "0123456789",
                "beneficiary_name": "Mrs. Ngozi Okafor",
            },
        )
        await SplitService.create_rule(
            db,
            user,
            {
                "name": "Brother Upkeep",
                "rule_type": RuleType.FIXED,
                "destination_type": DestinationType.EXTERNAL_BANK,
                "fixed_amount_minor": 5_000_000,  # 50,000 NGN
                "priority": 3,
                "is_active": True,
                "bank_code": "011",
                "account_number": "3011223344",
                "beneficiary_name": "Chinedu Okafor",
            },
        )
        await SplitService.create_rule(
            db,
            user,
            {
                "name": "House Savings Vault",
                "rule_type": RuleType.FIXED,
                "destination_type": DestinationType.SAVINGS_VAULT,
                "fixed_amount_minor": 20_000_000,  # 200,000 NGN
                "priority": 4,
                "is_active": True,
                "vault_account_id": house_vault.id,
            },
        )

        await PayCycleService.upsert_pay_cycle(
            db,
            user.id,
            {
                "frequency": PayCycleFrequency.MONTHLY,
                "day_of_month": 25,
                "expected_salary_minor": 60_000_000,  # 600,000 NGN
                "auto_execute_from_wallet": False,
                "reminder_days_before": 2,
                "is_active": True,
            },
        )

        print("Seeded PaySplit demo user successfully!")
        print(f"  Email:           {SEED_EMAIL}")
        print(f"  Password:        {SEED_PASSWORD}")
        print(f"  User ID:         {user.id}")
        print(f"  Virtual Account: {va.account_number} ({va.bank_name})")
        print("  Expected Salary: 600,000.00 NGN (60,000,000 kobo)")
        print("  Rules:           10% Emergency Fund, 100k Mother, 50k Brother, 200k House Savings")


if __name__ == "__main__":
    asyncio.run(seed())
