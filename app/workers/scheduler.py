import logging
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.services.pay_cycle_service import PayCycleService

logger = logging.getLogger(__name__)
_scheduler: AsyncIOScheduler | None = None


async def job_check_pay_cycles() -> None:
    """Periodic job to send pay-cycle reminders and execute due standing splits."""
    async with AsyncSessionLocal() as db:
        try:
            summary = await PayCycleService.run_pay_cycle_checks(db)
            if summary["reminders_sent"] or summary["cycles_executed"]:
                logger.info("Pay cycle check completed: %s", summary)
        except Exception:
            logger.exception("Error during pay cycle check job")


async def job_retry_failed_payouts() -> None:
    """Periodic job to retry failed external transfers with exponential backoff."""
    async with AsyncSessionLocal() as db:
        try:
            summary = await PayCycleService.retry_failed_payouts(db)
            if any(summary.values()):
                logger.info("Payout retry pass completed: %s", summary)
        except Exception:
            logger.exception("Error during payout retry job")


def start_scheduler() -> AsyncIOScheduler | None:
    """Initialize and start APScheduler with persistent SQLAlchemy job store."""
    global _scheduler
    settings = get_settings()
    if not settings.SCHEDULER_ENABLED:
        logger.info("APScheduler disabled by configuration")
        return None

    if _scheduler is not None and _scheduler.running:
        return _scheduler

    jobstores = {}
    if ":memory:" not in settings.SYNC_DATABASE_URL:
        jobstores["default"] = SQLAlchemyJobStore(url=settings.SYNC_DATABASE_URL)

    _scheduler = AsyncIOScheduler(jobstores=jobstores, timezone="UTC")
    _scheduler.add_job(
        job_check_pay_cycles,
        trigger="interval",
        seconds=settings.PAY_CYCLE_CHECK_INTERVAL_SECONDS,
        id="paysplit_pay_cycle_check",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    _scheduler.add_job(
        job_retry_failed_payouts,
        trigger="interval",
        seconds=settings.PAYOUT_RETRY_INTERVAL_SECONDS,
        id="paysplit_payout_retry",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    _scheduler.start()
    logger.info("APScheduler started (jobstore=%s)", "sqlalchemy" if jobstores else "memory")
    return _scheduler


def shutdown_scheduler() -> None:
    """Gracefully shut down APScheduler on application exit."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("APScheduler stopped")
    _scheduler = None
