from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from app.api.routes import auth, kyc, ledger, pay_cycles, splits, webhooks
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, Base, engine
from app.core.exceptions import PaySplitError, http_exception_handler, paysplit_exception_handler
from app.core.logging import setup_logging
from app.core.security import limiter
from app.services.ledger_service import LedgerService
from app.workers.scheduler import shutdown_scheduler, start_scheduler


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    setup_logging(debug=settings.DEBUG)

    # Ensure tables exist when running with SQLite local fallback
    if settings.is_sqlite:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as db:
        try:
            await LedgerService.ensure_system_accounts(db)
            await db.commit()
        except Exception:
            await db.rollback()

    start_scheduler()
    try:
        yield
    finally:
        shutdown_scheduler()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.APP_NAME,
        description=(
            "Automated salary-splitting fintech backend featuring KYC & dedicated virtual accounts, "
            "an immutable double-entry ledger, priority-ordered percentage & fixed split rules, "
            "Paystack sandbox payouts with retries, and APScheduler pay-cycle automation."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_exception_handler(PaySplitError, paysplit_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["Health"])
    async def health_check() -> dict[str, str]:
        return {"status": "ok", "service": settings.APP_NAME, "payment_mode": settings.PAYMENT_MODE}

    app.include_router(auth.router, prefix=settings.API_V1_PREFIX)
    app.include_router(kyc.router, prefix=settings.API_V1_PREFIX)
    app.include_router(ledger.router, prefix=settings.API_V1_PREFIX)
    app.include_router(splits.router, prefix=settings.API_V1_PREFIX)
    app.include_router(pay_cycles.router, prefix=settings.API_V1_PREFIX)
    app.include_router(webhooks.router)

    return app


app = create_app()
