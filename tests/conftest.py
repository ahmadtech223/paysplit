"""Pytest fixtures for PaySplit unit and integration tests."""
import os
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure test settings before importing app modules
os.environ["APP_ENV"] = "test"
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["PAYMENT_MODE"] = "mock"
os.environ["PAYSTACK_WEBHOOK_SECRET"] = "whsec_test_mock_secret"
os.environ["RATE_LIMIT_AUTH"] = "1000/minute"
os.environ["EXPOSE_PASSWORD_RESET_TOKEN"] = "true"
os.environ["RATE_LIMIT_DEFAULT"] = "1000/minute"

from app.core.database import Base, create_engine_and_sessionmaker, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.ledger_service import LedgerService  # noqa: E402
from app.services.payment_gateway import MockPaystackAdapter  # noqa: E402


@pytest_asyncio.fixture
async def test_db(tmp_path):
    """Create a fresh isolated SQLite database for each test."""
    db_file = tmp_path / "test_paysplit.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with session_factory() as session:
        await LedgerService.ensure_system_accounts(session)
        await session.commit()

    yield session_factory

    MockPaystackAdapter.simulated_failures.clear()
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_db) -> AsyncSession:
    async with test_db() as session:
        yield session


@pytest_asyncio.fixture
async def client(test_db):
    """FastAPI async test client wired to the isolated test DB."""
    app = create_app()

    async def _override_get_db():
        async with test_db() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _override_get_db

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
        yield ac
