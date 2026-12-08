import calendar
from datetime import datetime, timedelta, timezone
from croniter import croniter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationDomainError
from app.models.enums import (
    NotificationType,
    PayCycleFrequency,
    PayoutStatus,
    TriggerSource,
)
from app.models.payment import NotificationLog, PayCycle, PayoutTransfer
from app.services.inflow_service import InflowService
from app.services.ledger_service import LedgerService
from app.services.payment_gateway import PaymentGatewayAdapter, get_payment_gateway


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def compute_next_run_at(
    *,
    frequency: PayCycleFrequency,
    day_of_month: int | None,
    day_of_week: int | None,
    cron_expression: str | None,
    from_dt: datetime | None = None,
) -> datetime:
    """Calculate the next UTC execution timestamp for a pay cycle."""
    now = _ensure_utc(from_dt or datetime.now(timezone.utc))

    if frequency == PayCycleFrequency.MONTHLY:
        dom = day_of_month or 25
        year, month = now.year, now.month
        last_day = calendar.monthrange(year, month)[1]
        candidate = datetime(year, month, min(dom, last_day), 9, 0, 0, tzinfo=timezone.utc)
        if candidate <= now:
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
            last_day = calendar.monthrange(year, month)[1]
            candidate = datetime(year, month, min(dom, last_day), 9, 0, 0, tzinfo=timezone.utc)
        return candidate

    if frequency == PayCycleFrequency.BIWEEKLY:
        target_dow = day_of_week if day_of_week is not None else 4  # Friday
        days_ahead = (target_dow - now.weekday()) % 7
        candidate = (now + timedelta(days=days_ahead)).replace(hour=9, minute=0, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=14)
        return candidate

    if frequency == PayCycleFrequency.CUSTOM_CRON:
        if not cron_expression or not croniter.is_valid(cron_expression):
            raise ValidationDomainError("Invalid cron expression")
        itr = croniter(cron_expression, now)
        return _ensure_utc(itr.get_next(datetime))

    raise ValidationDomainError(f"Unsupported frequency: {frequency}")


class PayCycleService:
    """Manages pay cycle configuration, reminders, standing executions, and payout retries."""

    @staticmethod
    async def upsert_pay_cycle(db: AsyncSession, user_id: str, payload: dict) -> PayCycle:
        next_run = compute_next_run_at(
            frequency=payload["frequency"],
            day_of_month=payload.get("day_of_month"),
            day_of_week=payload.get("day_of_week"),
            cron_expression=payload.get("cron_expression"),
        )
        res = await db.execute(select(PayCycle).where(PayCycle.user_id == user_id))
        cycle = res.scalar_one_or_none()
        if cycle is None:
            cycle = PayCycle(
                user_id=user_id,
                frequency=payload["frequency"],
                day_of_month=payload.get("day_of_month"),
                day_of_week=payload.get("day_of_week"),
                cron_expression=payload.get("cron_expression"),
                expected_salary_minor=payload["expected_salary_minor"],
                auto_execute_from_wallet=payload.get("auto_execute_from_wallet", False),
                reminder_days_before=payload.get("reminder_days_before", 2),
                is_active=payload.get("is_active", True),
                next_run_at=next_run,
            )
            db.add(cycle)
        else:
            cycle.frequency = payload["frequency"]
            cycle.day_of_month = payload.get("day_of_month")
            cycle.day_of_week = payload.get("day_of_week")
            cycle.cron_expression = payload.get("cron_expression")
            cycle.expected_salary_minor = payload["expected_salary_minor"]
            cycle.auto_execute_from_wallet = payload.get("auto_execute_from_wallet", False)
            cycle.reminder_days_before = payload.get("reminder_days_before", 2)
            cycle.is_active = payload.get("is_active", True)
            cycle.next_run_at = next_run

        await db.commit()
        await db.refresh(cycle)
        return cycle

    @staticmethod
    async def get_pay_cycle(db: AsyncSession, user_id: str) -> PayCycle:
        res = await db.execute(select(PayCycle).where(PayCycle.user_id == user_id))
        cycle = res.scalar_one_or_none()
        if cycle is None:
            raise NotFoundError("Pay cycle has not been configured yet")
        return cycle

    @staticmethod
    async def run_pay_cycle_checks(
        db: AsyncSession,
        *,
        now: datetime | None = None,
        gateway: PaymentGatewayAdapter | None = None,
    ) -> dict[str, int]:
        """Scan active pay cycles for reminders and standing wallet-funded executions."""
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        res = await db.execute(
            select(PayCycle)
            .options(selectinload(PayCycle.user))
            .where(PayCycle.is_active.is_(True))
        )
        cycles = list(res.scalars().all())

        reminders_sent = 0
        cycles_executed = 0

        for cycle in cycles:
            next_run = _ensure_utc(cycle.next_run_at)
            reminder_window_start = next_run - timedelta(days=cycle.reminder_days_before)

            # 1. Pre-check / reminder notification
            if reminder_window_start <= current_time < next_run:
                last_rem = _ensure_utc(cycle.last_reminder_at) if cycle.last_reminder_at else None
                if last_rem is None or last_rem < reminder_window_start:
                    db.add(
                        NotificationLog(
                            user_id=cycle.user_id,
                            notification_type=NotificationType.PAY_CYCLE_REMINDER,
                            title="Upcoming Pay Cycle Pre-Check",
                            message=(
                                f"Your {cycle.frequency.value} pay cycle is scheduled for "
                                f"{next_run.date().isoformat()} (expected: {cycle.expected_salary_minor / 100:,.2f} NGN)."
                            ),
                        )
                    )
                    cycle.last_reminder_at = current_time
                    reminders_sent += 1

            # 2. Due cycle execution
            if current_time >= next_run:
                if cycle.auto_execute_from_wallet and cycle.user is not None:
                    wallet = await LedgerService.get_or_create_user_main_wallet(db, cycle.user_id)
                    if wallet.balance_minor > 0:
                        exec_key = f"cycle:{cycle.id}:{next_run.strftime('%Y%m%d%H%M')}"
                        await InflowService.execute_splits(
                            db,
                            user=cycle.user,
                            execution_idempotency_key=exec_key,
                            inflow_transaction_id=None,
                            reference_prefix=f"CYC-{next_run.strftime('%Y%m%d')}",
                            gross_amount_minor=cycle.expected_salary_minor,
                            trigger_source=TriggerSource.SCHEDULED_CYCLE,
                            gateway=gateway,
                        )
                        cycles_executed += 1

                cycle.last_run_at = current_time
                cycle.next_run_at = compute_next_run_at(
                    frequency=cycle.frequency,
                    day_of_month=cycle.day_of_month,
                    day_of_week=cycle.day_of_week,
                    cron_expression=cycle.cron_expression,
                    from_dt=current_time,
                )

        await db.commit()
        return {"reminders_sent": reminders_sent, "cycles_executed": cycles_executed}

    @staticmethod
    async def retry_failed_payouts(
        db: AsyncSession,
        *,
        now: datetime | None = None,
        gateway: PaymentGatewayAdapter | None = None,
    ) -> dict[str, int]:
        """Retry failed external bank transfers with exponential backoff; reverse if exhausted."""
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        settings = get_settings()
        adapter = gateway or get_payment_gateway()

        res = await db.execute(
            select(PayoutTransfer).where(
                PayoutTransfer.status == PayoutStatus.FAILED,
                PayoutTransfer.next_retry_at.is_not(None),
                PayoutTransfer.next_retry_at <= current_time,
            )
        )
        candidates = list(res.scalars().all())

        succeeded = 0
        rescheduled = 0
        reversed_count = 0

        for payout in candidates:
            if payout.attempt_count >= payout.max_attempts:
                # Exhausted retries -> automatic ledger reversal back to main wallet
                await LedgerService.reverse_transaction(
                    db,
                    original_tx_id=payout.ledger_transaction_id,
                    idempotency_key=f"rev-payout:{payout.id}",
                    reason=f"Payout failed after {payout.attempt_count} attempts: {payout.last_error}",
                )
                payout.status = PayoutStatus.REVERSED
                payout.next_retry_at = None
                db.add(
                    NotificationLog(
                        user_id=payout.user_id,
                        notification_type=NotificationType.PAYOUT_REVERSED,
                        title="External Payout Reversed to Main Wallet",
                        message=(
                            f"Transfer of {payout.amount_minor / 100:,.2f} {payout.currency} to "
                            f"{payout.beneficiary_name} failed after {payout.attempt_count} attempts and was refunded."
                        ),
                    )
                )
                reversed_count += 1
                continue

            payout.attempt_count += 1
            retry_ref = f"{payout.provider_reference}-R{payout.attempt_count}"
            result = await adapter.initiate_transfer(
                amount_minor=payout.amount_minor,
                currency=payout.currency,
                bank_code=payout.bank_code,
                account_number=payout.account_number,
                beneficiary_name=payout.beneficiary_name,
                reference=retry_ref,
                reason=f"PaySplit Retry #{payout.attempt_count}",
            )
            payout.provider_transfer_code = result.provider_transfer_code or payout.provider_transfer_code
            if result.status == "SUCCESS":
                payout.status = PayoutStatus.SUCCESS
                payout.next_retry_at = None
                payout.last_error = None
                succeeded += 1
            elif result.status == "PENDING":
                payout.status = PayoutStatus.PENDING
                payout.next_retry_at = None
            else:
                payout.last_error = result.error_message
                if payout.attempt_count >= payout.max_attempts:
                    await LedgerService.reverse_transaction(
                        db,
                        original_tx_id=payout.ledger_transaction_id,
                        idempotency_key=f"rev-payout:{payout.id}",
                        reason=f"Payout failed after {payout.attempt_count} attempts: {result.error_message}",
                    )
                    payout.status = PayoutStatus.REVERSED
                    payout.next_retry_at = None
                    db.add(
                        NotificationLog(
                            user_id=payout.user_id,
                            notification_type=NotificationType.PAYOUT_REVERSED,
                            title="External Payout Reversed to Main Wallet",
                            message=(
                                f"Transfer of {payout.amount_minor / 100:,.2f} {payout.currency} to "
                                f"{payout.beneficiary_name} failed permanently and was refunded."
                            ),
                        )
                    )
                    reversed_count += 1
                else:
                    delay_seconds = settings.PAYOUT_RETRY_BASE_SECONDS * (2 ** (payout.attempt_count - 1))
                    payout.next_retry_at = current_time + timedelta(seconds=delay_seconds)
                    rescheduled += 1

        await db.commit()
        return {
            "succeeded": succeeded,
            "rescheduled": rescheduled,
            "reversed": reversed_count,
        }
