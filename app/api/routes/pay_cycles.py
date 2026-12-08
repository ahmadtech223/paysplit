from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.payment import NotificationLog
from app.models.user import User
from app.schemas.payment import (
    NotificationResponse,
    PayCycleResponse,
    PayCycleUpsertRequest,
)
from app.services.pay_cycle_service import PayCycleService

router = APIRouter(prefix="/pay-cycles", tags=["Pay Cycle Scheduling"])


@router.put(
    "",
    response_model=PayCycleResponse,
    summary="Configure or update the user's recurring salary pay cycle",
)
async def upsert_pay_cycle(
    payload: PayCycleUpsertRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PayCycleResponse:
    cycle = await PayCycleService.upsert_pay_cycle(db, current_user.id, payload.model_dump())
    return PayCycleResponse.model_validate(cycle)


@router.get(
    "",
    response_model=PayCycleResponse,
    summary="Get the user's configured pay cycle",
)
async def get_pay_cycle(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PayCycleResponse:
    cycle = await PayCycleService.get_pay_cycle(db, current_user.id)
    return PayCycleResponse.model_validate(cycle)


@router.post(
    "/trigger-check",
    summary="Manually trigger pay-cycle reminders and due standing split checks",
)
async def trigger_pay_cycle_check(
    _current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    return await PayCycleService.run_pay_cycle_checks(db)


@router.post(
    "/retry-payouts",
    summary="Manually trigger retry pass for failed external bank payouts",
)
async def trigger_payout_retries(
    _current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    return await PayCycleService.retry_failed_payouts(db)


@router.get(
    "/notifications",
    response_model=list[NotificationResponse],
    summary="List notifications for pay-cycle reminders, splits, and payouts",
)
async def list_notifications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[NotificationResponse]:
    res = await db.execute(
        select(NotificationLog)
        .where(NotificationLog.user_id == current_user.id)
        .order_by(NotificationLog.created_at.desc())
        .limit(50)
    )
    return [NotificationResponse.model_validate(n) for n in res.scalars().all()]
