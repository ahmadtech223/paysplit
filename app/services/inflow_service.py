from datetime import datetime, timedelta, timezone
import uuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.models.enums import (
    AccountType,
    DestinationType,
    EntryType,
    KYCStatus,
    NotificationType,
    PayoutStatus,
    SplitExecutionStatus,
    SplitItemStatus,
    TransactionType,
    TriggerSource,
)
from app.models.ledger import Transaction
from app.models.payment import NotificationLog, PayoutTransfer
from app.models.split import SplitExecution, SplitExecutionItem, SplitProfile, SplitRule
from app.models.user import User, VirtualAccount
from app.services.ledger_service import LedgerLineInput, LedgerService
from app.services.payment_gateway import PaymentGatewayAdapter, get_payment_gateway
from app.services.split_service import calculate_split_allocations


class InflowService:
    """Handles inbound salary deposits, automatic split execution, and external payouts."""

    @classmethod
    async def process_salary_inflow(
        cls,
        db: AsyncSession,
        *,
        user: User,
        amount_minor: int,
        reference: str,
        trigger_source: TriggerSource,
        narration: str = "Salary Deposit",
        currency: str = "NGN",
        gateway: PaymentGatewayAdapter | None = None,
    ) -> dict:
        """Credit user's main wallet (if external inflow) and execute split rules idempotently."""
        system_accounts = await LedgerService.ensure_system_accounts(db, currency=currency)
        wallet = await LedgerService.get_or_create_user_main_wallet(db, user.id, currency=currency)

        inflow_idempotency_key = f"inflow:{user.id}:{reference}"
        inflow_tx, replayed = await LedgerService.post_transaction(
            db,
            idempotency_key=inflow_idempotency_key,
            tx_type=TransactionType.SALARY_INFLOW,
            reference=reference,
            description=narration,
            user_id=user.id,
            metadata={"trigger_source": trigger_source.value, "gross_amount_minor": amount_minor},
            lines=[
                LedgerLineInput(
                    account_id=system_accounts[AccountType.SYSTEM_CLEARING].id,
                    entry_type=EntryType.DEBIT,
                    amount_minor=amount_minor,
                    currency=currency,
                ),
                LedgerLineInput(
                    account_id=wallet.id,
                    entry_type=EntryType.CREDIT,
                    amount_minor=amount_minor,
                    currency=currency,
                ),
            ],
        )

        if replayed:
            exec_res = await db.execute(
                select(SplitExecution)
                .options(selectinload(SplitExecution.items))
                .where(SplitExecution.inflow_transaction_id == inflow_tx.id)
            )
            existing_exec = exec_res.scalar_one_or_none()
            payouts = await cls._get_payouts_for_execution(db, existing_exec)
            await db.refresh(wallet)
            return {
                "idempotent_replay": True,
                "inflow_transaction_id": inflow_tx.id,
                "reference": reference,
                "gross_amount_minor": amount_minor,
                "wallet_balance_after_minor": wallet.balance_minor,
                "split_execution": existing_exec,
                "payouts": payouts,
            }

        db.add(
            NotificationLog(
                user_id=user.id,
                notification_type=NotificationType.SALARY_RECEIVED,
                title="Salary Inflow Received",
                message=f"Received {amount_minor / 100:,.2f} {currency} (ref: {reference}).",
            )
        )

        execution, payouts = await cls.execute_splits(
            db,
            user=user,
            execution_idempotency_key=f"inflow:{inflow_tx.id}",
            inflow_transaction_id=inflow_tx.id,
            reference_prefix=reference,
            gross_amount_minor=amount_minor,
            trigger_source=trigger_source,
            currency=currency,
            gateway=gateway,
        )

        await db.commit()
        await db.refresh(wallet)
        if execution is not None:
            await db.refresh(execution, attribute_names=["items"])
        for payout in payouts:
            await db.refresh(payout)

        return {
            "idempotent_replay": False,
            "inflow_transaction_id": inflow_tx.id,
            "reference": reference,
            "gross_amount_minor": amount_minor,
            "wallet_balance_after_minor": wallet.balance_minor,
            "split_execution": execution,
            "payouts": payouts,
        }

    @classmethod
    async def execute_splits(
        cls,
        db: AsyncSession,
        *,
        user: User,
        execution_idempotency_key: str,
        inflow_transaction_id: str | None,
        reference_prefix: str,
        gross_amount_minor: int,
        trigger_source: TriggerSource,
        currency: str = "NGN",
        gateway: PaymentGatewayAdapter | None = None,
    ) -> tuple[SplitExecution | None, list[PayoutTransfer]]:
        """Execute active split rules for an inflow or standing cycle transaction."""
        existing_res = await db.execute(
            select(SplitExecution)
            .options(selectinload(SplitExecution.items))
            .where(SplitExecution.idempotency_key == execution_idempotency_key)
        )
        existing_exec = existing_res.scalar_one_or_none()
        if existing_exec is not None:
            return existing_exec, await cls._get_payouts_for_execution(db, existing_exec)

        profile_res = await db.execute(
            select(SplitProfile)
            .options(selectinload(SplitProfile.rules))
            .where(SplitProfile.user_id == user.id)
        )
        profile = profile_res.scalar_one_or_none()
        if profile is None or not profile.is_active or user.kyc_status != KYCStatus.VERIFIED:
            return None, []

        wallet = await LedgerService.get_or_create_user_main_wallet(db, user.id, currency=currency)
        system_accounts = await LedgerService.ensure_system_accounts(db, currency=currency)
        adapter = gateway or get_payment_gateway()
        settings = get_settings()

        # Available funds for splitting: bounded by the gross amount and current wallet balance
        available_for_split = min(gross_amount_minor, wallet.balance_minor)
        plan = calculate_split_allocations(
            gross_amount_minor=gross_amount_minor,
            available_balance_minor=available_for_split,
            rules=list(profile.rules),
            policy=profile.insufficient_funds_policy,
        )

        execution = SplitExecution(
            user_id=user.id,
            idempotency_key=execution_idempotency_key,
            inflow_transaction_id=inflow_transaction_id,
            trigger_source=trigger_source,
            gross_amount_minor=plan.gross_amount_minor,
            allocated_amount_minor=plan.allocated_amount_minor,
            unallocated_remainder_minor=plan.unallocated_remainder_minor,
            status=plan.status,
        )
        db.add(execution)
        await db.flush()

        payouts: list[PayoutTransfer] = []

        for planned in plan.items:
            rule: SplitRule = planned.rule
            ledger_tx_id: str | None = None
            item_status = planned.status
            item_reason = planned.reason

            if planned.executed_amount_minor > 0:
                if rule.destination_type == DestinationType.SAVINGS_VAULT:
                    tx_type = TransactionType.SAVINGS_DEPOSIT
                    dest_account_id = rule.vault_account_id
                else:
                    tx_type = TransactionType.EXTERNAL_TRANSFER
                    dest_account_id = system_accounts[AccountType.EXTERNAL_SETTLEMENT].id

                split_tx, _ = await LedgerService.post_transaction(
                    db,
                    idempotency_key=f"split:{execution_idempotency_key}:rule:{rule.id}",
                    tx_type=tx_type,
                    reference=f"SPL-{reference_prefix[:16]}-{rule.priority}",
                    description=f"Split '{rule.name}' ({rule.destination_type.value})",
                    user_id=user.id,
                    metadata={"execution_id": execution.id, "rule_id": rule.id},
                    lines=[
                        LedgerLineInput(
                            account_id=wallet.id,
                            entry_type=EntryType.DEBIT,
                            amount_minor=planned.executed_amount_minor,
                            currency=currency,
                        ),
                        LedgerLineInput(
                            account_id=dest_account_id,
                            entry_type=EntryType.CREDIT,
                            amount_minor=planned.executed_amount_minor,
                            currency=currency,
                        ),
                    ],
                )
                ledger_tx_id = split_tx.id

            exec_item = SplitExecutionItem(
                execution_id=execution.id,
                rule_id=rule.id,
                rule_name=rule.name,
                rule_type=rule.rule_type,
                destination_type=rule.destination_type,
                requested_amount_minor=planned.requested_amount_minor,
                executed_amount_minor=planned.executed_amount_minor,
                status=item_status,
                reason=item_reason,
                ledger_transaction_id=ledger_tx_id,
            )
            db.add(exec_item)
            await db.flush()

            if (
                planned.executed_amount_minor > 0
                and rule.destination_type == DestinationType.EXTERNAL_BANK
                and ledger_tx_id is not None
            ):
                payout_ref = f"PAY-{uuid.uuid4().hex[:14].upper()}"
                payout = PayoutTransfer(
                    user_id=user.id,
                    execution_item_id=exec_item.id,
                    ledger_transaction_id=ledger_tx_id,
                    idempotency_key=f"payout:{execution_idempotency_key}:rule:{rule.id}",
                    amount_minor=planned.executed_amount_minor,
                    currency=currency,
                    bank_code=rule.bank_code or "",
                    account_number=rule.account_number or "",
                    beneficiary_name=rule.beneficiary_name or rule.name,
                    provider="paystack_mock" if settings.PAYMENT_MODE == "mock" else "paystack",
                    provider_reference=payout_ref,
                    status=PayoutStatus.PENDING,
                    attempt_count=1,
                    max_attempts=settings.PAYOUT_MAX_RETRIES,
                )
                result = await adapter.initiate_transfer(
                    amount_minor=payout.amount_minor,
                    currency=payout.currency,
                    bank_code=payout.bank_code,
                    account_number=payout.account_number,
                    beneficiary_name=payout.beneficiary_name,
                    reference=payout_ref,
                    reason=f"PaySplit: {rule.name}",
                )
                payout.provider = result.provider
                payout.provider_transfer_code = result.provider_transfer_code
                if result.status == "SUCCESS":
                    payout.status = PayoutStatus.SUCCESS
                elif result.status == "PENDING":
                    payout.status = PayoutStatus.PENDING
                else:
                    payout.status = PayoutStatus.FAILED
                    payout.last_error = result.error_message
                    payout.next_retry_at = datetime.now(timezone.utc) + timedelta(
                        seconds=settings.PAYOUT_RETRY_BASE_SECONDS
                    )
                    db.add(
                        NotificationLog(
                            user_id=user.id,
                            notification_type=NotificationType.PAYOUT_FAILED,
                            title=f"External Transfer Queued for Retry ({rule.name})",
                            message=f"Transfer to {payout.beneficiary_name} failed attempt 1: {result.error_message}",
                        )
                    )
                db.add(payout)
                payouts.append(payout)

        notif_type = (
            NotificationType.SPLIT_COMPLETED
            if execution.status == SplitExecutionStatus.COMPLETED
            else NotificationType.SPLIT_PARTIAL
        )
        db.add(
            NotificationLog(
                user_id=user.id,
                notification_type=notif_type,
                title=f"Salary Split {execution.status.value.title()}",
                message=(
                    f"Allocated {execution.allocated_amount_minor / 100:,.2f} {currency} of "
                    f"{execution.gross_amount_minor / 100:,.2f} {currency}. "
                    f"Remainder in main wallet: {execution.unallocated_remainder_minor / 100:,.2f} {currency}."
                ),
            )
        )
        await db.flush()
        return execution, payouts

    @staticmethod
    async def find_user_by_virtual_account(db: AsyncSession, account_number: str) -> User:
        res = await db.execute(
            select(VirtualAccount)
            .options(selectinload(VirtualAccount.user))
            .where(VirtualAccount.account_number == account_number, VirtualAccount.is_active.is_(True))
        )
        va = res.scalar_one_or_none()
        if va is None or va.user is None:
            raise NotFoundError(f"No active virtual account found for {account_number}")
        return va.user

    @staticmethod
    async def _get_payouts_for_execution(
        db: AsyncSession, execution: SplitExecution | None
    ) -> list[PayoutTransfer]:
        if execution is None or not execution.items:
            return []
        item_ids = [item.id for item in execution.items]
        res = await db.execute(
            select(PayoutTransfer).where(PayoutTransfer.execution_item_id.in_(item_ids))
        )
        return list(res.scalars().all())
