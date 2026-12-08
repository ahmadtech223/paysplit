import uuid
from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, NotFoundError, ValidationDomainError
from app.models.enums import TriggerSource
from app.models.payment import PayCycle
from app.models.user import User
from app.schemas.payment import (
    InflowResponse,
    PaystackWebhookPayload,
    PayoutTransferResponse,
    SimulateInflowRequest,
)
from app.schemas.split import SplitExecutionResponse
from app.services.inflow_service import InflowService
from app.services.payment_gateway import get_payment_gateway

router = APIRouter(tags=["Payments & Webhooks"])


@router.post(
    "/webhooks/salary-inflow",
    response_model=InflowResponse,
    status_code=status.HTTP_200_OK,
    summary="Payment provider webhook for incoming salary deposits (HMAC-SHA512 verified)",
)
async def salary_inflow_webhook(
    request: Request,
    x_paystack_signature: str | None = Header(default=None, alias="x-paystack-signature"),
    db: AsyncSession = Depends(get_db),
) -> InflowResponse:
    raw_body = await request.body()
    gateway = get_payment_gateway()
    if not gateway.verify_webhook_signature(raw_body, x_paystack_signature):
        raise AuthenticationError("Invalid webhook HMAC signature")

    payload = PaystackWebhookPayload.model_validate_json(raw_body)
    user = await InflowService.find_user_by_virtual_account(db, payload.data.account_number)
    result = await InflowService.process_salary_inflow(
        db,
        user=user,
        amount_minor=payload.data.amount,
        reference=payload.data.reference,
        trigger_source=TriggerSource.WEBHOOK,
        narration=payload.data.narration or "Salary Inflow Webhook",
        currency=payload.data.currency,
        gateway=gateway,
    )
    return _to_inflow_response(result)


@router.post(
    "/dev/simulate-inflow",
    response_model=InflowResponse,
    status_code=status.HTTP_200_OK,
    summary="Simulate an incoming salary deposit for testing and live demos",
)
async def simulate_salary_inflow(
    payload: SimulateInflowRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InflowResponse:
    target_user = current_user
    if payload.user_id and payload.user_id != current_user.id:
        res = await db.execute(select(User).where(User.id == payload.user_id))
        target_user = res.scalar_one_or_none()
        if target_user is None:
            raise NotFoundError("Target user not found")

    amount_minor = payload.amount_minor
    if amount_minor is None:
        cycle_res = await db.execute(select(PayCycle).where(PayCycle.user_id == target_user.id))
        cycle = cycle_res.scalar_one_or_none()
        if cycle is None:
            raise ValidationDomainError(
                "Provide amount_minor or configure a pay cycle expected_salary_minor first"
            )
        amount_minor = cycle.expected_salary_minor

    reference = payload.reference or f"SIM-{uuid.uuid4().hex[:12].upper()}"
    result = await InflowService.process_salary_inflow(
        db,
        user=target_user,
        amount_minor=amount_minor,
        reference=reference,
        trigger_source=TriggerSource.SIMULATED,
        narration=payload.narration,
    )
    return _to_inflow_response(result)


def _to_inflow_response(result: dict) -> InflowResponse:
    execution = result["split_execution"]
    return InflowResponse(
        idempotent_replay=result["idempotent_replay"],
        inflow_transaction_id=result["inflow_transaction_id"],
        reference=result["reference"],
        gross_amount_minor=result["gross_amount_minor"],
        wallet_balance_after_minor=result["wallet_balance_after_minor"],
        split_execution=SplitExecutionResponse.model_validate(execution) if execution else None,
        payouts=[PayoutTransferResponse.model_validate(p) for p in result["payouts"]],
    )
