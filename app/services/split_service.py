from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.exceptions import AuthorizationError, NotFoundError, ValidationDomainError
from app.models.enums import (
    AccountType,
    DestinationType,
    InsufficientFundsPolicy,
    KYCStatus,
    RuleType,
    SplitExecutionStatus,
    SplitItemStatus,
)
from app.models.ledger import Account
from app.models.split import SplitExecution, SplitProfile, SplitRule
from app.models.user import User


@dataclass(frozen=True)
class PlannedSplitItem:
    rule: SplitRule
    requested_amount_minor: int
    executed_amount_minor: int
    status: SplitItemStatus
    reason: str | None = None


@dataclass(frozen=True)
class AllocationPlan:
    gross_amount_minor: int
    allocated_amount_minor: int
    unallocated_remainder_minor: int
    status: SplitExecutionStatus
    items: list[PlannedSplitItem]


def calculate_split_allocations(
    *,
    gross_amount_minor: int,
    available_balance_minor: int,
    rules: list[SplitRule],
    policy: InsufficientFundsPolicy,
) -> AllocationPlan:
    """Pure deterministic split math engine (integer minor units + Decimal percentages).

    Percentage rules compute against `gross_amount_minor`.
    Rules are evaluated in ascending priority order against `available_balance_minor`.
    """
    sorted_rules = sorted(
        (r for r in rules if r.is_active),
        key=lambda r: (r.priority, r.created_at),
    )

    remaining = available_balance_minor
    allocated_total = 0
    planned_items: list[PlannedSplitItem] = []
    stopped_due_to_shortfall = False

    for rule in sorted_rules:
        if rule.rule_type == RuleType.PERCENTAGE:
            pct = Decimal(str(rule.percentage or "0"))
            requested = int(
                (Decimal(gross_amount_minor) * pct / Decimal("100")).quantize(
                    Decimal("1"), rounding=ROUND_DOWN
                )
            )
        else:
            requested = int(rule.fixed_amount_minor or 0)

        if stopped_due_to_shortfall:
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=requested,
                    executed_amount_minor=0,
                    status=SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS,
                    reason="Stopped after higher-priority shortfall",
                )
            )
            continue

        if requested <= 0:
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=0,
                    executed_amount_minor=0,
                    status=SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS,
                    reason="Computed allocation rounded to 0 minor units",
                )
            )
            continue

        if requested <= remaining:
            remaining -= requested
            allocated_total += requested
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=requested,
                    executed_amount_minor=requested,
                    status=SplitItemStatus.EXECUTED,
                )
            )
            continue

        # Insufficient remaining funds for full requested amount
        if policy == InsufficientFundsPolicy.PARTIAL_FILL and remaining > 0:
            executed = remaining
            remaining = 0
            allocated_total += executed
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=requested,
                    executed_amount_minor=executed,
                    status=SplitItemStatus.PARTIAL,
                    reason=f"Partially funded ({executed} of {requested} minor units) due to insufficient funds",
                )
            )
        elif policy == InsufficientFundsPolicy.STOP_ON_SHORTFALL:
            stopped_due_to_shortfall = True
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=requested,
                    executed_amount_minor=0,
                    status=SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS,
                    reason=f"Insufficient funds (needed {requested}, available {remaining}); halting lower rules",
                )
            )
        else:
            # SKIP_AND_CONTINUE (or PARTIAL_FILL when remaining == 0)
            planned_items.append(
                PlannedSplitItem(
                    rule=rule,
                    requested_amount_minor=requested,
                    executed_amount_minor=0,
                    status=SplitItemStatus.SKIPPED_INSUFFICIENT_FUNDS,
                    reason=f"Insufficient funds (needed {requested}, available {remaining})",
                )
            )

    if not planned_items:
        overall_status = SplitExecutionStatus.COMPLETED
    elif all(item.status == SplitItemStatus.EXECUTED for item in planned_items):
        overall_status = SplitExecutionStatus.COMPLETED
    elif allocated_total > 0:
        overall_status = SplitExecutionStatus.PARTIAL
    else:
        overall_status = SplitExecutionStatus.FAILED

    return AllocationPlan(
        gross_amount_minor=gross_amount_minor,
        allocated_amount_minor=allocated_total,
        unallocated_remainder_minor=remaining,
        status=overall_status,
        items=planned_items,
    )


class SplitService:
    """CRUD and validation for split profiles and rules."""

    @staticmethod
    async def get_or_create_profile(db: AsyncSession, user_id: str) -> SplitProfile:
        res = await db.execute(
            select(SplitProfile)
            .options(selectinload(SplitProfile.rules))
            .where(SplitProfile.user_id == user_id)
        )
        profile = res.scalar_one_or_none()
        if profile is None:
            profile = SplitProfile(user_id=user_id)
            db.add(profile)
            await db.flush()
            await db.refresh(profile, attribute_names=["rules"])
        return profile

    @classmethod
    async def update_profile(
        cls,
        db: AsyncSession,
        user_id: str,
        *,
        insufficient_funds_policy: InsufficientFundsPolicy,
        is_active: bool,
    ) -> SplitProfile:
        profile = await cls.get_or_create_profile(db, user_id)
        profile.insufficient_funds_policy = insufficient_funds_policy
        profile.is_active = is_active
        await db.commit()
        await db.refresh(profile)
        return profile

    @classmethod
    async def list_rules(cls, db: AsyncSession, user_id: str) -> list[SplitRule]:
        res = await db.execute(
            select(SplitRule)
            .where(SplitRule.user_id == user_id)
            .order_by(SplitRule.priority.asc(), SplitRule.created_at.asc())
        )
        return list(res.scalars().all())

    @staticmethod
    async def _validate_percentage_cap(
        db: AsyncSession,
        user_id: str,
        candidate_percentage: Decimal | None,
        exclude_rule_id: str | None = None,
    ) -> None:
        if candidate_percentage is None:
            return
        res = await db.execute(
            select(SplitRule).where(
                SplitRule.user_id == user_id,
                SplitRule.rule_type == RuleType.PERCENTAGE,
                SplitRule.is_active.is_(True),
            )
        )
        total = Decimal("0.00")
        for existing in res.scalars().all():
            if exclude_rule_id and existing.id == exclude_rule_id:
                continue
            total += Decimal(str(existing.percentage or "0"))
        if total + candidate_percentage > Decimal("100.00"):
            raise ValidationDomainError(
                f"Total active percentage rules ({total + candidate_percentage}%) cannot exceed 100%"
            )

    @staticmethod
    async def _validate_vault(db: AsyncSession, user_id: str, vault_account_id: str) -> None:
        res = await db.execute(
            select(Account).where(
                Account.id == vault_account_id,
                Account.user_id == user_id,
                Account.account_type == AccountType.SAVINGS_VAULT,
            )
        )
        if res.scalar_one_or_none() is None:
            raise NotFoundError("Savings vault account not found for this user")

    @classmethod
    async def create_rule(cls, db: AsyncSession, user: User, payload: dict) -> SplitRule:
        if payload.get("is_active", True) and user.kyc_status != KYCStatus.VERIFIED:
            raise AuthorizationError(
                "KYC verification is required before activating live split rules"
            )

        profile = await cls.get_or_create_profile(db, user.id)
        if payload["destination_type"] == DestinationType.SAVINGS_VAULT:
            await cls._validate_vault(db, user.id, payload["vault_account_id"])

        if payload["rule_type"] == RuleType.PERCENTAGE and payload.get("is_active", True):
            await cls._validate_percentage_cap(db, user.id, payload["percentage"])

        rule = SplitRule(
            profile_id=profile.id,
            user_id=user.id,
            name=payload["name"],
            rule_type=payload["rule_type"],
            destination_type=payload["destination_type"],
            percentage=payload.get("percentage"),
            fixed_amount_minor=payload.get("fixed_amount_minor"),
            priority=payload.get("priority", 1),
            is_active=payload.get("is_active", True),
            vault_account_id=payload.get("vault_account_id"),
            bank_code=payload.get("bank_code"),
            account_number=payload.get("account_number"),
            beneficiary_name=payload.get("beneficiary_name"),
        )
        db.add(rule)
        await db.commit()
        await db.refresh(rule)
        return rule

    @classmethod
    async def get_rule(cls, db: AsyncSession, user_id: str, rule_id: str) -> SplitRule:
        res = await db.execute(
            select(SplitRule).where(SplitRule.id == rule_id, SplitRule.user_id == user_id)
        )
        rule = res.scalar_one_or_none()
        if rule is None:
            raise NotFoundError("Split rule not found")
        return rule

    @classmethod
    async def update_rule(
        cls, db: AsyncSession, user_id: str, rule_id: str, updates: dict
    ) -> SplitRule:
        rule = await cls.get_rule(db, user_id, rule_id)

        if "vault_account_id" in updates and updates["vault_account_id"] is not None:
            if rule.destination_type != DestinationType.SAVINGS_VAULT:
                raise ValidationDomainError("Cannot set vault_account_id on an external bank rule")
            await cls._validate_vault(db, user_id, updates["vault_account_id"])

        if "percentage" in updates and updates["percentage"] is not None:
            if rule.rule_type != RuleType.PERCENTAGE:
                raise ValidationDomainError("Cannot set percentage on a FIXED rule")
            if rule.is_active:
                await cls._validate_percentage_cap(
                    db, user_id, updates["percentage"], exclude_rule_id=rule.id
                )

        if "fixed_amount_minor" in updates and updates["fixed_amount_minor"] is not None:
            if rule.rule_type != RuleType.FIXED:
                raise ValidationDomainError("Cannot set fixed_amount_minor on a PERCENTAGE rule")

        for field, value in updates.items():
            if value is not None:
                setattr(rule, field, value)

        await db.commit()
        await db.refresh(rule)
        return rule

    @classmethod
    async def set_rule_active(
        cls, db: AsyncSession, user: User, rule_id: str, is_active: bool
    ) -> SplitRule:
        rule = await cls.get_rule(db, user.id, rule_id)
        if is_active:
            if user.kyc_status != KYCStatus.VERIFIED:
                raise AuthorizationError(
                    "KYC verification is required before activating live split rules"
                )
            if rule.rule_type == RuleType.PERCENTAGE:
                await cls._validate_percentage_cap(
                    db, user.id, rule.percentage, exclude_rule_id=rule.id
                )
        rule.is_active = is_active
        await db.commit()
        await db.refresh(rule)
        return rule

    @classmethod
    async def reorder_rules(
        cls, db: AsyncSession, user_id: str, orders: list[dict]
    ) -> list[SplitRule]:
        rules = await cls.list_rules(db, user_id)
        rules_by_id = {r.id: r for r in rules}
        for item in orders:
            rid = item["rule_id"]
            if rid not in rules_by_id:
                raise NotFoundError(f"Split rule {rid} not found")
            rules_by_id[rid].priority = item["priority"]
        await db.commit()
        return await cls.list_rules(db, user_id)

    @classmethod
    async def delete_rule(cls, db: AsyncSession, user_id: str, rule_id: str) -> None:
        rule = await cls.get_rule(db, user_id, rule_id)
        await db.delete(rule)
        await db.commit()

    @staticmethod
    async def list_executions(db: AsyncSession, user_id: str, limit: int = 20) -> list[SplitExecution]:
        res = await db.execute(
            select(SplitExecution)
            .options(selectinload(SplitExecution.items))
            .where(SplitExecution.user_id == user_id)
            .order_by(SplitExecution.created_at.desc())
            .limit(limit)
        )
        return list(res.scalars().all())
