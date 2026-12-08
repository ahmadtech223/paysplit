from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.payment import PayoutTransfer
from app.models.user import User
from app.schemas.payment import PayoutTransferResponse
from app.schemas.split import (
    SplitExecutionResponse,
    SplitProfileResponse,
    SplitProfileUpdateRequest,
    SplitRuleCreateRequest,
    SplitRuleReorderRequest,
    SplitRuleResponse,
    SplitRuleUpdateRequest,
)
from app.services.split_service import SplitService

router = APIRouter(prefix="/splits", tags=["Split Rules Engine"])


@router.get(
    "/profile",
    response_model=SplitProfileResponse,
    summary="Get user's split profile and insufficient-funds policy",
)
async def get_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitProfileResponse:
    profile = await SplitService.get_or_create_profile(db, current_user.id)
    await db.commit()
    return SplitProfileResponse.model_validate(profile)


@router.put(
    "/profile",
    response_model=SplitProfileResponse,
    summary="Update split profile policy (SKIP_AND_CONTINUE, PARTIAL_FILL, STOP_ON_SHORTFALL)",
)
async def update_profile(
    payload: SplitProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitProfileResponse:
    profile = await SplitService.update_profile(
        db,
        current_user.id,
        insufficient_funds_policy=payload.insufficient_funds_policy,
        is_active=payload.is_active,
    )
    return SplitProfileResponse.model_validate(profile)


@router.get(
    "/rules",
    response_model=list[SplitRuleResponse],
    summary="List all split rules ordered by priority",
)
async def list_rules(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SplitRuleResponse]:
    rules = await SplitService.list_rules(db, current_user.id)
    return [SplitRuleResponse.model_validate(r) for r in rules]


@router.post(
    "/rules",
    response_model=SplitRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new percentage or fixed-amount split rule",
)
async def create_rule(
    payload: SplitRuleCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitRuleResponse:
    rule = await SplitService.create_rule(db, current_user, payload.model_dump())
    return SplitRuleResponse.model_validate(rule)


@router.put(
    "/rules/reorder",
    response_model=list[SplitRuleResponse],
    summary="Reorder split rules by priority",
)
async def reorder_rules(
    payload: SplitRuleReorderRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SplitRuleResponse]:
    rules = await SplitService.reorder_rules(
        db,
        current_user.id,
        [item.model_dump() for item in payload.orders],
    )
    return [SplitRuleResponse.model_validate(r) for r in rules]


@router.get(
    "/rules/{rule_id}",
    response_model=SplitRuleResponse,
    summary="Get a single split rule by ID",
)
async def get_rule(
    rule_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitRuleResponse:
    rule = await SplitService.get_rule(db, current_user.id, rule_id)
    return SplitRuleResponse.model_validate(rule)


@router.patch(
    "/rules/{rule_id}",
    response_model=SplitRuleResponse,
    summary="Update a split rule",
)
async def update_rule(
    rule_id: str,
    payload: SplitRuleUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitRuleResponse:
    rule = await SplitService.update_rule(
        db,
        current_user.id,
        rule_id,
        payload.model_dump(exclude_unset=True),
    )
    return SplitRuleResponse.model_validate(rule)


@router.post(
    "/rules/{rule_id}/pause",
    response_model=SplitRuleResponse,
    summary="Pause an active split rule",
)
async def pause_rule(
    rule_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitRuleResponse:
    rule = await SplitService.set_rule_active(db, current_user, rule_id, is_active=False)
    return SplitRuleResponse.model_validate(rule)


@router.post(
    "/rules/{rule_id}/resume",
    response_model=SplitRuleResponse,
    summary="Resume a paused split rule (requires KYC verification)",
)
async def resume_rule(
    rule_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SplitRuleResponse:
    rule = await SplitService.set_rule_active(db, current_user, rule_id, is_active=True)
    return SplitRuleResponse.model_validate(rule)


@router.delete(
    "/rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a split rule",
)
async def delete_rule(
    rule_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await SplitService.delete_rule(db, current_user.id, rule_id)


@router.get(
    "/executions",
    response_model=list[SplitExecutionResponse],
    summary="List recent salary split execution batches and per-rule breakdowns",
)
async def list_executions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SplitExecutionResponse]:
    executions = await SplitService.list_executions(db, current_user.id)
    return [SplitExecutionResponse.model_validate(e) for e in executions]


@router.get(
    "/payouts",
    response_model=list[PayoutTransferResponse],
    summary="List external beneficiary payouts and retry/settlement status",
)
async def list_payouts(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[PayoutTransferResponse]:
    res = await db.execute(
        select(PayoutTransfer)
        .where(PayoutTransfer.user_id == current_user.id)
        .order_by(PayoutTransfer.created_at.desc())
        .limit(50)
    )
    return [PayoutTransferResponse.model_validate(p) for p in res.scalars().all()]
